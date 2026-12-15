# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Worker entry-point checks without loading Kokoro or touching robot hardware."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, mock_open, patch

from speech import Speech
from speech import client


ROOT = Path(__file__).resolve().parents[1]


class SpeechClientTests(unittest.TestCase):
    def test_worker_launch_uses_repo_root_and_preserves_configuration(self):
        self.assertEqual(client.ROOT, ROOT)
        environment = {
            'DND_REACHY_SOURCE': '/tmp/reachy-source',
            'DND_SPEECH_PYTHON': sys.executable,
            'DND_VOICE': 'bm_george',
            'DND_VOICE_SPEED': '.92',
            'DND_TTS_PROVIDER': 'cuda',
        }
        with patch.dict(os.environ, environment), \
                patch('speech.client.Path.open', mock_open()) as open_log, \
                patch('speech.client.subprocess.Popen', return_value=MagicMock()) as launch, \
                patch('speech.client.threading.Thread') as thread:
            thread.return_value.is_alive.return_value = False
            speech = Speech()
            try:
                command = launch.call_args.args[0]
                self.assertEqual(command, [
                    sys.executable, '-u', '-m', 'speech.scripts.worker',
                    '--source', '/tmp/reachy-source', '--voice', 'bm_george',
                    '--speed', '.92', '--provider', 'cuda',
                ])
                self.assertEqual(launch.call_args.kwargs['cwd'], ROOT)
                self.assertEqual(launch.call_args.kwargs['stdin'], subprocess.PIPE)
                self.assertIs(launch.call_args.kwargs['stdout'], open_log.return_value)
                self.assertIs(launch.call_args.kwargs['stderr'], open_log.return_value)
            finally:
                speech.close()
        # Parse the actual launched module with the stock Python interpreter.
        # --help exits before model loading, speaker access, or robot connection.
        result = subprocess.run(command + ['--help'], cwd=ROOT,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--provider', result.stdout)

    def test_package_import_from_another_directory_does_not_load_robot_or_ml(self):
        check = (
            'import sys; from speech import Speech; '
            'assert Speech.__module__ == "speech.client"; '
            'assert not any(name in sys.modules for name in '
            '("numpy", "onnxruntime", "kokoro_onnx", "reachy_mini", "speech.scripts.worker"))'
        )
        with tempfile.TemporaryDirectory() as elsewhere:
            result = subprocess.run([sys.executable, '-c', check], cwd=elsewhere,
                                    env={**os.environ, 'PYTHONPATH': str(ROOT)},
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
