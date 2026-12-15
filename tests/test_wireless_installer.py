# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise installer orchestration with fake dependencies; never install packages."""
import contextlib
import hashlib
from importlib.metadata import PackageNotFoundError
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'speech/scripts/setup-wireless.sh'
INSTALLER = runpy.run_path(str(SCRIPT.with_name('setup-speech.py')))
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
        self.python = self.bin / 'fixture-python'
        # Record the CLI calls. Each fake venv gets its own copy of this recorder.
        self.executable(self.python, r'''#!/usr/bin/env python3
import json, os, pathlib, shutil, sys
with open(os.environ['WIRELESS_TEST_LOG'], 'a') as out:
    out.write(json.dumps(sys.argv) + '\n')
if sys.argv[1:4] == ['-I', '-m', 'venv']:
    target = pathlib.Path(sys.argv[4]) / 'bin/python'
    target.parent.mkdir(parents=True)
    shutil.copy(sys.argv[0], target)
''')
        self.checker = self.source / 'scripts/setup_jetson.sh'
        self.executable(self.checker, r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['WIRELESS_TEST_LOG'], 'a') as out:
    out.write(json.dumps(sys.argv) + '\n')
print('Selected: fixture-platform')
''')
        self.cpu = self.root / 'new wireless venv-phonemizer'
        self.wheel = self.source / '.cache/jetson-wheels/fixture-platform/ort.whl'
        self.wheel.parent.mkdir(parents=True)
        with zipfile.ZipFile(self.wheel, 'w') as archive:
            archive.writestr('ort.dist-info/METADATA', 'Name: onnxruntime-gpu\nVersion: 1.24.0\n')
            archive.writestr('ort.dist-info/WHEEL', 'Tag: cp312-cp312-linux_aarch64\n')
        manifest = {'platforms': {'fixture-platform': {
            'wheel_tag': 'cp312-cp312-linux_aarch64',
            'wheels': {'onnxruntime_gpu': {
                'filename': self.wheel.name, 'distribution': 'onnxruntime-gpu', 'version': '1.24.0',
                'size': self.wheel.stat().st_size, 'sha256': hashlib.sha256(self.wheel.read_bytes()).hexdigest(),
            }},
        }}}
        (self.source / 'packaging/jetson-wheels.json').write_text(json.dumps(manifest))

    @staticmethod
    def executable(path, text):
        path.write_text(text)
        path.chmod(0o755)

    def run_setup(self, *args):
        return subprocess.run(['bash', str(SCRIPT), *args], env=self.env,
                              text=True, capture_output=True, timeout=15)

    def options(self):
        return ['--source', str(self.source), '--venv', str(self.venv),
                '--python', str(self.python), '--skip-system-packages']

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
        self.assertEqual(self.commands(), [[str(self.checker), '--check-only', '--python', str(self.python)]])
        self.assertFalse(self.cpu.exists())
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
        self.assertIn('assistant USB .venv', result.stderr)
        self.assertEqual(self.commands(), [])

    def test_wrong_revision_and_dirty_checkout_are_rejected(self):
        for key, value in (('WIRELESS_TEST_REVISION', 'wrong'), ('WIRELESS_TEST_DIRTY', ' M requirements.txt')):
            with self.subTest(key=key):
                self.env[key] = value
                self.assertNotEqual(self.run_setup(*self.options()).returncode, 0)
                self.env.pop(key)
        self.assertEqual(self.commands(), [])
        self.assertFalse(self.venv.exists())

    def test_corrupt_gpu_wheel_is_rejected_before_creating_either_environment(self):
        self.wheel.write_bytes(b'x' * self.wheel.stat().st_size)
        result = self.run_setup(*self.options())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SHA-256', result.stderr)
        self.assertFalse(self.venv.exists())
        self.assertFalse(self.cpu.exists())

    def check_install(self, version, constraints, *options):
        result = self.run_setup(*self.options(), *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        gpu = str(self.venv / 'bin/python')
        cpu = str(self.cpu / 'bin/python')
        speech = ROOT / 'speech'
        pip = ['-I', '-m', 'pip', '--isolated']
        install = [gpu, *pip, 'install', '-c', str(speech / constraints)]
        self.assertEqual(self.commands(), [
            [str(self.checker), '--check-only', '--python', str(self.python)],
            [str(self.python), '-I', '-m', 'venv', str(self.venv)],
            [str(self.python), '-I', '-m', 'venv', str(self.cpu)],
            [*install, '-r', str(speech / 'requirements-gpu.txt'), 'reachy-mini==' + version],
            [gpu, *pip, 'uninstall', '-y', 'onnxruntime', 'onnxruntime-gpu'],
            [*install, str(self.wheel)],
            [cpu, *pip, 'install', '-r', str(speech / 'requirements-phonemizer.txt')],
            [gpu, '-I', '-c', INSTALLER['GPU_AUDIT'], version, '1.24.0'],
            [cpu, *pip, 'check'],
            [cpu, '-I', '-c', INSTALLER['CPU_AUDIT']],
        ])
        self.assertFalse((self.source / '.venv').exists())

    def test_default_sdk_restores_gpu_wheel_and_audits_both_environments(self):
        self.check_install('1.11.0', 'constraints-wireless.txt')

    def test_explicit_1_9_uses_matching_constraints_and_keeps_gpu_restore(self):
        self.check_install('1.9.0', 'constraints-wireless-1.9.txt', '--sdk-version', '1.9.0')

    def audit(self, output, returncode=1, sdk_version='1.11.0', installed_version=None):
        # Execute the installer's GPU audit against controlled package metadata and SDK imports.
        ort = types.ModuleType('onnxruntime')
        ort.get_available_providers = lambda: ['CUDAExecutionProvider']
        sdk = types.ModuleType('reachy_mini.io.ws_client')
        sdk.WSClient = mock.Mock(side_effect=AssertionError('Must not construct a robot client'))
        moves = types.ModuleType('reachy_mini.motion.recorded_move')
        moves.RecordedMoves = mock.Mock(side_effect=AssertionError('Must not load robot moves'))
        versions = {'reachy-mini': installed_version or sdk_version, 'numpy': '2.5.2', 'onnxruntime-gpu': '1.24.0'}

        def version(name):
            if name not in versions:
                raise PackageNotFoundError(name)
            return versions[name]

        result = subprocess.CompletedProcess([], returncode, stdout=output, stderr='')
        with mock.patch.dict(sys.modules, {mod.__name__: mod for mod in (ort, sdk, moves)}), \
                mock.patch('importlib.metadata.version', side_effect=version), \
                mock.patch('importlib.util.find_spec', return_value=None), \
                mock.patch.object(sys, 'argv', ['-c', sdk_version, '1.24.0']), \
                mock.patch('subprocess.run', return_value=result) as run, contextlib.redirect_stdout(io.StringIO()):
            exec(compile(INSTALLER['GPU_AUDIT'], 'GPU_AUDIT', 'exec'), {})
        run.assert_called_once_with([sys.executable, '-I', '-m', 'pip', '--isolated', 'check'],
                                    text=True, capture_output=True)
        sdk.WSClient.assert_not_called()
        moves.RecordedMoves.assert_not_called()

    def test_audit_accepts_only_matching_sdk_missing_cpu_distribution(self):
        self.audit('reachy-mini 1.11.0 requires onnxruntime, which is not installed.')
        self.audit('No broken requirements found.', returncode=0)

    def test_audit_verifies_requested_sdk_version_instead_of_accepting_any_wireless_sdk(self):
        self.audit('No broken requirements found.', returncode=0, sdk_version='1.9.0')
        with self.assertRaisesRegex(AssertionError, 'Wrong Reachy SDK version'):
            self.audit('No broken requirements found.', returncode=0,
                       sdk_version='1.9.0', installed_version='1.11.0')

    def test_audit_rejects_unrelated_or_real_version_conflicts(self):
        for output in ('nvidia-cusparselt-cu13 0.8.1 is not supported on this platform',
                       'reachy-mini 1.11.0 has requirement numpy>=2.2.5, but you have numpy 1.26.4.',
                       'reachy-mini 1.9.0 requires onnxruntime, which is not installed.',
                       'kokoro-onnx 1.0 requires onnxruntime, which is not installed.',
                       'unrecognized 1.0 requires onnxruntime, which is not installed.'):
            with self.subTest(output=output), self.assertRaises(SystemExit):
                self.audit(output)
        for code in (1, 2):
            with self.subTest(returncode=code), self.assertRaises(SystemExit):
                self.audit('', returncode=code)


if __name__ == '__main__':
    unittest.main()
