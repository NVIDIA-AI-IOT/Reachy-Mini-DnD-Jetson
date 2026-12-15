# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise installer orchestration with fake dependencies; never install packages."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'speech/scripts/setup-wireless.sh'
REVISION = '1afddebb493c9fe935a7ddf0dc77633cdfd93217'


class WirelessInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source with spaces'
        self.venv = self.root / 'new wireless venv'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        (self.source / 'scripts').mkdir(parents=True)
        (self.source / 'packaging').mkdir()
        self.log = self.root / 'commands.jsonl'
        self.env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        WIRELESS_TEST_LOG=str(self.log))
        self.executable(self.bin / 'git', f'''#!/usr/bin/env python3
import os, sys
if sys.argv[-2:] == ['rev-parse', 'HEAD']:
    print(os.environ.get('WIRELESS_TEST_REVISION', '{REVISION}'))
elif 'status' in sys.argv:
    print(os.environ.get('WIRELESS_TEST_DIRTY', ''), end='')
else:
    raise SystemExit('Unexpected git command')
''')
        # Make it impossible for a fixture to run apt or escalate privileges.
        self.executable(self.bin / 'sudo', '#!/bin/sh\necho "Unexpected sudo" >&2\nexit 93\n')
        self.fake_python = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['WIRELESS_TEST_LOG'], 'a') as out:
    out.write(json.dumps({'stage': 'sdk' if sys.argv[1:3] == ['-m', 'pip'] else 'audit',
                          'args': sys.argv[1:], 'constraint': os.environ.get('PIP_CONSTRAINT')}) + '\\n')
if sys.argv[1:2] == ['-']:
    sys.stdin.read()
'''
        self.executable(self.source / 'scripts/setup_jetson.sh', f'''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
stage = 'verify' if '--wheel-dir' in args else 'check' if '--check-only' in args else 'bootstrap'
with open(os.environ['WIRELESS_TEST_LOG'], 'a') as out:
    out.write(json.dumps({{'stage': stage, 'args': args, 'constraint': os.environ.get('PIP_CONSTRAINT'), 'cwd': os.getcwd()}}) + '\\n')
if stage == 'bootstrap':
    target = pathlib.Path(args[args.index('--venv') + 1]) / 'bin/python'
    target.parent.mkdir(parents=True)
    target.write_text({self.fake_python!r})
    target.chmod(0o755)
print('Selected: fixture-platform')
''')
        self.executable(self.source / 'scripts/install_jp72_gpu_wheels.sh', '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['WIRELESS_TEST_LOG'], 'a') as out:
    out.write(json.dumps({'stage': 'gpu', 'args': sys.argv[1:], 'venv': os.environ.get('VIRTUAL_ENV')}) + '\\n')
''')
        manifest = {'platforms': {'fixture-platform': {'wheels': {
            'ctranslate2': {'filename': 'ct2.whl'},
            'onnxruntime_gpu': {'filename': 'ort.whl'},
        }}}}
        (self.source / 'packaging/jetson-wheels.json').write_text(json.dumps(manifest))

    @staticmethod
    def executable(path, text):
        path.write_text(text)
        path.chmod(0o755)

    def run_setup(self, *args):
        return subprocess.run(['bash', str(SCRIPT), *args], env=self.env,
                              text=True, capture_output=True, timeout=15)

    def options(self):
        return ['--source', str(self.source), '--venv', str(self.venv), '--skip-system-packages']

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_help_and_invalid_options_do_not_run_dependencies(self):
        self.assertEqual(self.run_setup('--help').returncode, 0)
        for args in ([], ['--mode', 'typo'], ['--source'], ['--venv', '--check-only'],
                     [*self.options(), '--sdk-version', 'latest'], [*self.options(), '--sdk-version']):
            self.assertNotEqual(self.run_setup(*args).returncode, 0)
        self.assertEqual(self.commands(), [])
        self.assertFalse(self.venv.exists())

    def test_check_only_never_creates_environment(self):
        result = self.run_setup(*self.options(), '--check-only')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([row['stage'] for row in self.commands()], ['check'])
        self.assertFalse(self.venv.exists())

    def test_existing_target_is_preserved_before_platform_check(self):
        self.venv.mkdir()
        sentinel = self.venv / 'keep.txt'
        sentinel.write_text('working installation')
        result = self.run_setup(*self.options())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('already exists', result.stderr)
        self.assertEqual(sentinel.read_text(), 'working installation')
        self.assertEqual(self.commands(), [])

    def test_dangling_symlink_target_is_preserved(self):
        self.venv.symlink_to(self.root / 'missing')
        self.assertNotEqual(self.run_setup(*self.options()).returncode, 0)
        self.assertTrue(self.venv.is_symlink())
        self.assertEqual(self.commands(), [])

    def test_original_usb_path_is_rejected_even_if_missing(self):
        result = self.run_setup('--source', str(self.source), '--venv', str(self.source / '.venv'))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('separate Wireless', result.stderr)
        self.assertEqual(self.commands(), [])

    def test_wrong_revision_and_dirty_checkout_are_rejected(self):
        for key, value in (('WIRELESS_TEST_REVISION', 'wrong'), ('WIRELESS_TEST_DIRTY', ' M requirements.txt')):
            with self.subTest(key=key):
                self.env[key] = value
                self.assertNotEqual(self.run_setup(*self.options()).returncode, 0)
                self.env.pop(key)
        self.assertEqual(self.commands(), [])
        self.assertFalse(self.venv.exists())

    def test_sdk_upgrade_is_followed_by_verified_gpu_restore_and_audit(self):
        result = self.run_setup(*self.options())
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = self.commands()
        self.assertEqual([row['stage'] for row in rows], ['check', 'bootstrap', 'sdk', 'verify', 'gpu', 'audit'])
        self.assertEqual(rows[1]['constraint'], str(ROOT / 'speech/constraints.txt'))
        self.assertEqual(rows[1]['cwd'], str(self.source))
        self.assertEqual(rows[2]['constraint'], str(ROOT / 'speech/constraints-wireless.txt'))
        self.assertIn('reachy-mini==1.11.0', rows[2]['args'])
        self.assertEqual(rows[4]['venv'], str(self.venv))
        self.assertEqual(rows[4]['args'], [str(self.source / '.cache/jetson-wheels/fixture-platform' / name)
                                         for name in ('ct2.whl', 'ort.whl')])
        self.assertFalse((self.source / '.venv').exists())

    def test_explicit_1_9_uses_matching_constraints_and_keeps_gpu_restore(self):
        result = self.run_setup(*self.options(), '--sdk-version', '1.9.0')
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = self.commands()
        self.assertEqual([row['stage'] for row in rows], ['check', 'bootstrap', 'sdk', 'verify', 'gpu', 'audit'])
        self.assertEqual(rows[2]['constraint'], str(ROOT / 'speech/constraints-wireless-1.9.txt'))
        self.assertIn('reachy-mini==1.9.0', rows[2]['args'])
        self.assertNotIn('reachy-mini==1.11.0', rows[2]['args'])
        self.assertEqual(rows[-1]['args'], ['-', '1.9.0'])

    def audit(self, output, returncode=1, sdk_version='1.11.0', installed_version=None):
        # Execute the actual final audit with only package metadata/imports and
        # pip-check output replaced. No robot client is ever constructed.
        source = SCRIPT.read_text().rsplit('"$wireless_python" - "$sdk_version" <<\'PY\'\n', 1)[1].split('\nPY\n', 1)[0]
        ort = types.ModuleType('onnxruntime')
        ort.get_available_providers = lambda: ['CUDAExecutionProvider']
        sdk = types.ModuleType('reachy_mini.io.ws_client')
        sdk.WSClient = mock.Mock(side_effect=AssertionError('Must not construct a robot client'))
        versions = {'reachy-mini': installed_version or sdk_version, 'numpy': '2.5.2'}
        result = subprocess.CompletedProcess([], returncode, stdout=output, stderr='')
        with mock.patch.dict(sys.modules, {'onnxruntime': ort, 'reachy_mini.io.ws_client': sdk}), \
                mock.patch('importlib.metadata.version', side_effect=versions.__getitem__), \
                mock.patch.object(sys, 'argv', ['-', sdk_version]), \
                mock.patch('subprocess.run', return_value=result), contextlib.redirect_stdout(io.StringIO()):
            exec(compile(source, str(SCRIPT), 'exec'), {})
        sdk.WSClient.assert_not_called()

    def test_audit_accepts_only_known_missing_cpu_distribution(self):
        self.audit('\n'.join(f'{name} 1.0 requires onnxruntime, which is not installed.'
                            for name in ('kokoro-onnx', 'faster-whisper', 'chromadb', 'reachy-mini')))
        self.audit('No broken requirements found.', returncode=0)

    def test_audit_verifies_requested_sdk_version_instead_of_accepting_any_wireless_sdk(self):
        self.audit('No broken requirements found.', returncode=0, sdk_version='1.9.0')
        with self.assertRaisesRegex(AssertionError, 'Wrong Wireless SDK version'):
            self.audit('No broken requirements found.', returncode=0,
                       sdk_version='1.9.0', installed_version='1.11.0')

    def test_audit_rejects_unrelated_or_real_version_conflicts(self):
        for output in ('nvidia-cusparselt-cu13 0.8.1 is not supported on this platform',
                       'reachy-mini 1.11.0 has requirement numpy>=2.2.5, but you have numpy 1.26.4.',
                       'unrecognized 1.0 requires onnxruntime, which is not installed.'):
            with self.subTest(output=output), self.assertRaises(SystemExit):
                self.audit(output)
        for code in (1, 2):
            with self.subTest(returncode=code), self.assertRaises(SystemExit):
                self.audit('', returncode=code)


if __name__ == '__main__':
    unittest.main()
