# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Inspect generated image contexts without building images or starting services."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from missions import deploy


class NoticePackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.notices = {
            'LICENSE': 'Apache license fixture\n',
            'NOTICE': 'NVIDIA and upstream attribution fixture\n',
            'THIRD-PARTY-NOTICES.md': 'Dependency and bundled font notices fixture\n',
            'LICENSES/MIT.txt': 'MIT license fixture\n',
            'LICENSES/CC-BY-SA-4.0.txt': 'CC-BY-SA license fixture\n',
            'LICENSES/LicenseRef-DCO-1.1-Document.txt': 'DCO document license fixture\n',
        }
        for name, value in self.notices.items():
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(value)
        (self.root / 'LICENSES/Apache-2.0.txt').symlink_to('../LICENSE')
        (self.root / 'missions').mkdir()
        (self.root / 'missions/runtime.py').write_text('print("mission fixture")\n')
        (self.root / 'missions/Dockerfile').write_text('FROM scratch\n')
        selection = patch.object(deploy, 'ROOT', self.root)
        selection.start()
        self.addCleanup(selection.stop)

    def test_context_keeps_notices_and_working_license_link_without_private_evidence(self):
        private_names = (
            '.env', 'runtime/bridge-token', 'third_party/private-review.json',
            'LICENSES/.env.local', 'LICENSES/signing.key', 'LICENSES/server.pem',
            'LICENSES/review-evidence.txt', 'LICENSES/nested/approval.txt',
            'missions/.env.local', 'missions/certificate.key',
            'missions/private/server.pem', 'missions/__pycache__/cached.pyc',
        )
        for name in private_names:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('PRIVATE FIXTURE MUST NOT BE PACKAGED\n')

        contexts = []

        def inspect_context(arguments, **kwargs):
            context = Path(arguments[-1])
            contexts.append(context)
            for name, value in self.notices.items():
                self.assertEqual((context / name).read_text(), value, name)
            apache = context / 'LICENSES/Apache-2.0.txt'
            self.assertTrue(apache.is_symlink())
            self.assertEqual(apache.readlink(), Path('../LICENSE'))
            self.assertEqual(apache.resolve(), context / 'LICENSE')
            self.assertEqual(apache.read_text(), self.notices['LICENSE'])
            self.assertEqual((context / 'missions/runtime.py').read_text(),
                             'print("mission fixture")\n')
            self.assertTrue((context / 'missions/Dockerfile').is_file())
            for name in private_names:
                self.assertFalse((context / name).exists(), name)
            for file in context.rglob('*'):
                if file.is_file():
                    self.assertNotIn('PRIVATE FIXTURE', file.read_text(), str(file))

        with patch.object(deploy.subprocess, 'run', side_effect=inspect_context) as build, \
                patch('builtins.print'):
            deploy.image('fixture-base:local')
        build.assert_called_once()
        self.assertEqual(len(contexts), 1)
        self.assertFalse(contexts[0].exists())

    def test_unexpected_notice_symlinks_are_rejected_before_build(self):
        (self.root / '.env').write_text('PRIVATE FIXTURE MUST NOT BE PACKAGED\n')
        for name, target in (
            ('NOTICE', '.env'),
            ('LICENSES/MIT.txt', '../.env'),
            ('LICENSES/Apache-2.0.txt', '../.env'),
        ):
            with self.subTest(name=name):
                source = self.root / name
                original_link = source.readlink() if source.is_symlink() else None
                original_text = None if original_link else source.read_text()
                source.unlink()
                source.symlink_to(target)
                try:
                    with patch.object(deploy.subprocess, 'run') as build:
                        with self.assertRaises(ValueError):
                            deploy.image('fixture-base:local')
                        build.assert_not_called()
                finally:
                    source.unlink()
                    if original_link:
                        source.symlink_to(original_link)
                    else:
                        source.write_text(original_text)

    def test_missing_canonical_license_stops_build(self):
        (self.root / 'LICENSES/MIT.txt').unlink()
        with patch.object(deploy.subprocess, 'run') as build:
            with self.assertRaisesRegex(ValueError, 'Missing canonical license text: MIT.txt'):
                deploy.image('fixture-base:local')
            build.assert_not_called()


if __name__ == '__main__':
    unittest.main()
