# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise source checks and optional private evidence in isolated Git checkouts."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_metadata', ROOT / 'scripts/check-release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
# Reuse the real header without placing fixture SPDX declarations in this file.
SOURCE_HEADER = '\n'.join(Path(__file__).read_text().splitlines()[:2]) + '\n'


class ReleaseMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.checkout = self.folder / 'source'
        self.checkout.mkdir()
        self.git('init', '--quiet')
        for name in release.REQUIRED_DOCUMENTS:
            path = self.checkout / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('Release metadata fixture.\n')
        (self.checkout / 'REUSE.toml').write_text(SOURCE_HEADER + 'version = 1\n')
        (self.checkout / 'LICENSES/Apache-2.0.txt').unlink()
        (self.checkout / 'LICENSES/Apache-2.0.txt').symlink_to('../LICENSE')
        (self.checkout / 'app.py').write_text(SOURCE_HEADER + 'print("example")\n')
        self.git('add', '.')
        self.git('-c', 'user.name=Release Test', '-c', 'user.email=release@example.invalid',
                 '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null',
                 'commit', '--quiet', '-m', 'Fixture')

    def git(self, *arguments):
        return subprocess.run(['git', '-C', str(self.checkout), *arguments],
                              capture_output=True, text=True, check=True).stdout.strip()

    def run_check(self, *arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = release.main(['--root', str(self.checkout), *map(str, arguments)])
        return status, stdout.getvalue(), stderr.getvalue()

    def evidence(self, **changes):
        payload = {
            'schema_version': 1,
            'source_commit': self.git('rev-parse', 'HEAD'),
            'files': [{
                'path': 'app.py',
                'sha256': hashlib.sha256((self.checkout / 'app.py').read_bytes()).hexdigest(),
            }],
        }
        payload.update(changes)
        path = self.folder / 'evidence.json'
        path.write_text(json.dumps(payload))
        return path

    def test_source_checkout_without_third_party_passes(self):
        self.assertFalse((self.checkout / 'third_party').exists())
        status, stdout, stderr = self.run_check()
        self.assertEqual(status, 0, stderr)
        self.assertIn('External evidence checks skipped', stdout)
        self.assertIn('not release approval', stdout)

    def test_required_canonical_notices_and_licenses_cannot_be_missing(self):
        for name in ('NOTICE', 'THIRD-PARTY-NOTICES.md', 'LICENSES/MIT.txt',
                     'LICENSES/Apache-2.0.txt'):
            with self.subTest(path=name):
                path = self.checkout / name
                is_link, contents = path.is_symlink(), path.read_bytes()
                path.unlink()
                status, _, stderr = self.run_check()
                self.assertEqual(status, 1)
                self.assertIn(f'{name}: required release document is missing or empty', stderr)
                if is_link:
                    path.symlink_to('../LICENSE')
                else:
                    path.write_bytes(contents)

    def test_required_documents_cannot_point_outside_checkout(self):
        path = self.checkout / 'NOTICE'
        path.unlink()
        outside = self.folder / 'notice.txt'
        outside.write_text('Outside fixture.\n')
        path.symlink_to(outside)
        status, _, stderr = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn('outside the repository', stderr)

    def test_valid_private_manifest_checks_hashes_for_head(self):
        status, stdout, stderr = self.run_check('--evidence', self.evidence())
        self.assertEqual(status, 0, stderr)
        self.assertIn('1 file hashes matched for HEAD', stdout)
        self.assertNotIn('checks skipped', stdout)

    def test_checksum_mismatch_fails(self):
        evidence = self.evidence()
        (self.checkout / 'app.py').write_text(SOURCE_HEADER + 'print("changed")\n')
        status, _, stderr = self.run_check('--evidence', evidence)
        self.assertEqual(status, 1)
        self.assertIn('SHA-256 mismatch', stderr)

    def test_evidence_commit_must_be_full_current_head(self):
        for commit in ('0' * 40, self.git('rev-parse', '--short', 'HEAD'), None):
            with self.subTest(commit=commit):
                status, _, stderr = self.run_check('--evidence', self.evidence(source_commit=commit))
                self.assertEqual(status, 1)
                self.assertIn('source_commit must match', stderr)

    def test_evidence_paths_reject_traversal_and_noncanonical_aliases(self):
        for path in ('../outside.py', '/tmp/outside.py', 'a/../../outside.py',
                     './app.py', 'a//file.py', 'a\\file.py', ''):
            with self.subTest(path=path):
                evidence = self.evidence(files=[{'path': path, 'sha256': '0' * 64}])
                status, _, stderr = self.run_check('--evidence', evidence)
                self.assertEqual(status, 1)
                self.assertIn('repository path', stderr.lower())

    def test_evidence_paths_reject_symlink_escape(self):
        outside = self.folder / 'outside.txt'
        outside.write_text('Private fixture.\n')
        (self.checkout / 'escape.txt').symlink_to(outside)
        evidence = self.evidence(files=[{
            'path': 'escape.txt', 'sha256': hashlib.sha256(outside.read_bytes()).hexdigest(),
        }])
        status, _, stderr = self.run_check('--evidence', evidence)
        self.assertEqual(status, 1)
        self.assertIn('outside the repository', stderr)

    def test_duplicate_evidence_paths_fail(self):
        evidence = self.evidence()
        payload = json.loads(evidence.read_text())
        payload['files'] *= 2
        evidence.write_text(json.dumps(payload))
        status, _, stderr = self.run_check('--evidence', evidence)
        self.assertEqual(status, 1)
        self.assertIn('Duplicate evidence path', stderr)

    def test_malformed_or_empty_evidence_fails(self):
        for changes in ({'schema_version': True}, {'schema_version': 2}, {'files': []},
                        {'files': [None]}, {'files': [{'path': 'app.py', 'sha256': 'bad'}]}):
            with self.subTest(changes=changes):
                status, _, stderr = self.run_check('--evidence', self.evidence(**changes))
                self.assertEqual(status, 1)
                self.assertIn('evidence.json:', stderr)
        evidence = self.evidence()
        evidence.write_text('{invalid JSON')
        status, _, stderr = self.run_check('--evidence', evidence)
        self.assertEqual(status, 1)
        self.assertIn('cannot read external evidence', stderr)

    def test_evidence_is_kept_outside_source_checkout(self):
        evidence = self.evidence()
        inside = self.checkout / 'review-evidence.json'
        inside.write_bytes(evidence.read_bytes())
        status, _, stderr = self.run_check('--evidence', inside)
        self.assertEqual(status, 1)
        self.assertIn('outside the source checkout', stderr)

    def test_source_headers_are_still_required_in_any_directory(self):
        for name in ('app.py', 'third_party/unreviewed.py'):
            with self.subTest(path=name):
                path = self.checkout / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('print("missing header")\n')
                self.git('add', name)
                status, _, stderr = self.run_check()
                self.assertEqual(status, 1)
                self.assertIn(f'{name}: missing SPDX-', stderr)
                path.write_text(SOURCE_HEADER + 'print("restored")\n')

    def test_local_artifacts_still_cannot_be_tracked(self):
        path = self.checkout / 'models' / 'weights.gguf'
        path.parent.mkdir()
        path.write_bytes(b'fixture')
        self.git('add', 'models/weights.gguf')
        status, _, stderr = self.run_check()
        self.assertEqual(status, 1)
        self.assertIn('tracked local runtime', stderr)


if __name__ == '__main__':
    unittest.main()
