# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Setup checks use fixture hosts: no model, daemon, audio, or motors are started."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import config

_spec = importlib.util.spec_from_file_location('setup_check', Path(__file__).resolve().parents[1] / 'scripts/check-setup.py')
setup = importlib.util.module_from_spec(_spec)
# The executable script imports its adjacent config module, as it would from CLI.
with patch.dict(sys.modules, {'config': config}):
    _spec.loader.exec_module(setup)


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / '.env'

    def test_optional_file_keeps_environment_unchanged(self):
        env = {'DND_PORT': '9999', 'PATH': '/usr/bin'}
        self.assertEqual(config.load_environment(self.path, env), env)

    def test_quotes_comments_export_and_environment_precedence(self):
        self.path.write_text('''# setup
DND_PORT=8790 # browser
export DND_VOICE="bm_george"
DND_REACHY_SOURCE='/tmp/folder with # in name'
DND_EMPTY=
''')
        env = {'DND_PORT': '9900', 'PATH': '/usr/bin'}
        result = config.load_environment(self.path, env)
        self.assertEqual(result['DND_PORT'], '9900')
        self.assertEqual(result['DND_VOICE'], 'bm_george')
        self.assertEqual(result['DND_REACHY_SOURCE'], '/tmp/folder with # in name')
        self.assertEqual(result['DND_EMPTY'], '')
        self.assertEqual(env, {'DND_PORT': '9900', 'PATH': '/usr/bin'})

    def test_shell_syntax_remains_literal_data(self):
        marker = Path(self.temp.name) / 'must-not-exist'
        value = f'$(touch {marker}); `touch {marker}` $HOME ~'
        self.path.write_text(f"DND_EXAMPLE='{value}'\n")
        self.assertEqual(config.read_env(self.path)['DND_EXAMPLE'], value)
        self.assertFalse(marker.exists())

    def test_invalid_lines_explain_the_file_and_line_without_echoing_value(self):
        for invalid in ('DND_X="unclosed', 'DND_X=two words', 'PATH=/secret', 'not-an-assignment', 'DND_X=x\0y'):
            with self.subTest(invalid=invalid):
                self.path.write_text('# comment\n' + invalid + '\n')
                with self.assertRaises(config.ConfigError) as caught:
                    config.read_env(self.path)
                self.assertIn(f'{self.path}:2:', str(caught.exception))
                self.assertNotIn('/secret', str(caught.exception))

    def test_exec_passes_argument_boundaries_without_shell(self):
        with patch.object(config, 'load_environment', return_value={'DND_PORT': '9900'}), patch.object(config.os, 'execvpe') as execute:
            config.main(['--exec', 'python3', 'app.py', '--host', '$(literal)'])
        execute.assert_called_once_with('python3', ['python3', 'app.py', '--host', '$(literal)'], {'DND_PORT': '9900'})

    def test_launcher_uses_env_file_from_checkout_and_exported_override(self):
        project = Path(self.temp.name) / 'project'
        scripts = project / 'scripts'
        scripts.mkdir(parents=True)
        source = Path(__file__).resolve().parents[1] / 'scripts'
        for filename in ('start.sh', 'config.py'):
            (scripts / filename).write_text((source / filename).read_text())
        (project / '.env').write_text('DND_NARRATOR=scripted\nDND_PORT=9001\n')
        binaries = project / 'bin'
        binaries.mkdir()
        # These local fixture commands never contact systemd or HTTP endpoints.
        for name in ('systemctl', 'curl'):
            path = binaries / name
            path.write_text('#!/bin/sh\nexit 0\n')
            path.chmod(0o755)
        env = {'PATH': str(binaries) + ':/usr/bin:/bin', 'DND_PORT': '9002'}
        result = subprocess.run(['/bin/bash', str(scripts / 'start.sh')], env=env, text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('http://127.0.0.1:9002', result.stdout)
        self.assertNotIn('9001', result.stdout)


    def test_launcher_forwards_wireless_settings_without_contacting_services(self):
        project = Path(self.temp.name) / 'wireless-project'
        scripts = project / 'scripts'
        scripts.mkdir(parents=True)
        source = Path(__file__).resolve().parents[1] / 'scripts'
        for filename in ('start.sh', 'config.py'):
            (scripts / filename).write_text((source / filename).read_text())
        (project / '.env').write_text('DND_NARRATOR=scripted\nDND_REACHY_MODE=wireless\n'
                                    'DND_REACHY_HOST=reachy-mini.local\nDND_REACHY_PORT=9000\n')
        binaries = project / 'bin'
        binaries.mkdir()
        capture = project / 'launcher-arguments.json'
        stubs = {'systemctl': '#!/bin/sh\nexit 1\n', 'curl': '#!/bin/sh\nexit 0\n',
                 'systemd-run': '#!/usr/bin/python3\nimport json,sys\n'
                     + 'from pathlib import Path\nPath(' + repr(str(capture)) + ').write_text(json.dumps(sys.argv[1:]))\n'}
        for name, content in stubs.items():
            path = binaries / name
            path.write_text(content)
            path.chmod(0o755)
        result = subprocess.run(['/bin/bash', str(scripts / 'start.sh')],
                                env={'PATH': str(binaries) + ':/usr/bin:/bin', 'DND_REACHY_HOST': '10.0.0.42'},
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        arguments = json.loads(capture.read_text())
        for expected in ('--setenv=DND_REACHY_MODE=wireless', '--setenv=DND_REACHY_HOST=10.0.0.42',
                         '--setenv=DND_REACHY_PORT=9000'):
            self.assertIn(expected, arguments)
        self.assertNotIn('--setenv=DND_REACHY_HOST=reachy-mini.local', arguments)


class ModelLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = Path(__file__).resolve().parents[1]
        self.capture = self.root / 'model-arguments.json'
        self.server = self.root / 'fake llama-server'
        self.server.write_text('#!/usr/bin/python3\nimport json,sys\n'
                               + 'from pathlib import Path\nPath(' + repr(str(self.capture))
                               + ').write_text(json.dumps(sys.argv[1:]))\n')
        self.server.chmod(0o755)
        self.model = self.root / 'fixture model.gguf'
        self.model.write_text('No model weights; launcher fixture only.\n')

    def launch(self, **settings):
        environment = {'PATH': '/usr/bin:/bin', 'DND_LLAMA_SERVER': str(self.server),
                       'DND_MODEL_PATH': str(self.model), **settings}
        return subprocess.run(['/bin/bash', str(self.source / 'hermes/scripts/start-model.sh')],
                              env=environment, text=True, capture_output=True, timeout=5)

    def test_nemotron_launch_defaults_use_tested_memory_settings(self):
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        arguments = json.loads(self.capture.read_text())
        values = {'--model': str(self.model), '--alias': 'nemotron-3.5-bolt-e4b-q4km',
                  '--host': '127.0.0.1', '--port': '8081', '-ngl': '99', '-c': '4096',
                  '-np': '1', '-b': '128', '-ub': '128', '-fa': 'on', '--cache-ram': '0',
                  '--reasoning': 'off', '--reasoning-budget': '0',
                  '--chat-template-kwargs': '{"enable_thinking":false}'}
        for key, expected in values.items():
            self.assertEqual(arguments[arguments.index(key) + 1], expected, key)
        for flag in ('--mmap', '--no-mmproj', '--jinja'):
            self.assertIn(flag, arguments)
        self.assertNotIn('--no-mmap', arguments)

    def test_custom_alias_and_explicit_no_mmap_remain_configurable(self):
        result = self.launch(DND_MODEL_NAME='custom-local-model', DND_MODEL_MMAP='off')
        self.assertEqual(result.returncode, 0, result.stderr)
        arguments = json.loads(self.capture.read_text())
        self.assertEqual(arguments[arguments.index('--alias') + 1], 'custom-local-model')
        self.assertIn('--no-mmap', arguments)
        self.assertNotIn('--mmap', arguments)

    def test_invalid_mmap_setting_fails_before_starting_server(self):
        result = self.launch(DND_MODEL_MMAP='invalid')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DND_MODEL_MMAP must be on or off', result.stderr)
        self.assertFalse(self.capture.exists())

    def test_service_launcher_passes_matching_alias_and_mmap_from_env_file(self):
        project = self.root / 'project'
        scripts = project / 'scripts'
        scripts.mkdir(parents=True)
        for filename in ('start.sh', 'config.py'):
            (scripts / filename).write_text((self.source / 'scripts' / filename).read_text())
        (project / '.env').write_text('DND_MODEL_NAME=nemotron-3.5-bolt-e4b-q4km\nDND_MODEL_MMAP=on\n')
        binaries = project / 'bin'
        binaries.mkdir()
        capture = project / 'services.jsonl'
        stubs = {'systemctl': '#!/bin/sh\nexit 1\n', 'curl': '#!/bin/sh\nexit 0\n',
                 'systemd-run': '#!/usr/bin/python3\nimport json,sys\n'
                     + 'with open(' + repr(str(capture)) + ', "a") as stream:\n'
                     + '    stream.write(json.dumps(sys.argv[1:]) + "\\n")\n'}
        for name, content in stubs.items():
            binary = binaries / name
            binary.write_text(content)
            binary.chmod(0o755)
        result = subprocess.run(['/bin/bash', str(scripts / 'start.sh')],
                                env={'PATH': str(binaries) + ':/usr/bin:/bin'},
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in capture.read_text().splitlines()]
        self.assertEqual(len(calls), 2)
        for arguments in calls:
            self.assertIn('--setenv=DND_MODEL_NAME=nemotron-3.5-bolt-e4b-q4km', arguments)
        model = next(arguments for arguments in calls if '--unit=reachy-dnd-model' in arguments)
        self.assertIn('--setenv=DND_MODEL_MMAP=on', model)


def synthesis_report():
    return {'version': '1.24.0',
            'providers': ['CUDAExecutionProvider', 'CPUExecutionProvider'],
            'distributions': {'onnxruntime': None, 'onnxruntime-gpu': '1.24.0',
                              'kokoro-onnx': None, 'phonemizer-fork': None, 'espeakng-loader': None}}


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        selection = patch.object(setup.audio_output, 'SELECTION_PATH', self.root / 'runtime/audio-output.json')
        selection.start()
        self.addCleanup(selection.stop)
        self.env = {'PATH': '/fixture/bin', 'DND_MODEL_PATH': str(self.root / 'nemotron.gguf'),
                    'DND_LLAMA_SERVER': str(self.root / 'llama-server'),
                    'DND_HERMES_DIR': str(self.root / 'hermes'),
                    'DND_REACHY_SOURCE': str(self.root / 'reachy')}
        files = ('app.py', 'engine.py', 'hermes/narrator.py', 'speech/audio.py', 'speech/connection.py', 'speech/output.py', 'static/index.html',
                 'static/app.js', 'static/style.css', 'static/adventure-map.js', 'static/adventure-map.css',
                 'static/observer.js', 'static/observer.css', 'hermes/dashboard.py',
                 'hermes/session_history.py', 'hermes/game_skills.py', 'guardrails/observer.py',
                 'guardrails/content.py', 'guardrails/output.py',
                 'hermes/skills/dnd-respectful-play/SKILL.md',
                 'hermes/skills/dnd-conversation/SKILL.md', 'hermes/skills/dnd-action-rules/SKILL.md',
                 'hermes/skills/dnd-narration/SKILL.md', 'hermes/skills/reachy-capabilities/SKILL.md',
                 'nemotron.gguf', 'llama-server', 'hermes/run_agent.py', 'hermes/agent/agent_init.py',
                 'hermes/venv/bin/python', '.venv-speech/bin/python', '.venv-speech-phonemizer/bin/python',
                 'reachy/voices/kokoro-v1.0.onnx', 'reachy/voices/voices-v1.0.bin')
        for filename in files:
            path = self.root / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture')
            path.chmod(0o755)
        self.calls = []

    def fake_command(self, args, **kwargs):
        self.calls.append(args)
        if args[1:] == ['-I', str(setup.ROOT / 'speech/scripts/phonemize.py'), '--check']:
            return True, json.dumps({'event': 'ready', 'audit': {
                'role': 'phonemizer', 'modules': ['phonemizer', 'espeakng_loader'],
                'libraries': ['/fixture/libespeak-ng.so'], 'forbidden_modules': [], 'forbidden_libraries': []}})
        if '-c' in args:
            if args[2] == setup.WIRELESS_SDK_PROBE:
                return True, json.dumps({'version': '1.11.0', 'ws_client': True, 'missing': [], 'native_bindings': True})
            if args[2] == setup.TTS_RUNTIME_PROBE:
                return True, json.dumps(synthesis_report())
            return True, json.dumps({'version': [3, 12, 3], 'missing': []})
        if args[:4] == ['pactl', 'list', 'short', 'sinks']:
            return True, '1 alsa_output.usb_Reachy_Mini_Audio_1 module RUNNING'
        if args[:2] == ['pactl', 'get-sink-volume']:
            return True, 'Volume: front-left: 0 / 0% / -inf dB'
        if args[:2] == ['pactl', 'get-sink-mute']:
            return True, 'Mute: yes'
        return True, ''

    def fake_json(self, url):
        if url.endswith('/models'):
            raise OSError('model deliberately stopped')
        return {'robot_name': 'reachy_mini', 'state': 'running', 'version': '1.3.1',
                'backend_status': {'ready': False, 'error': None}, 'error': None}

    def report(self, mode='robot'):
        with patch.object(setup.shutil, 'which', return_value='/fixture/bin/command'), \
                patch.object(setup, 'command', side_effect=self.fake_command), \
                patch.object(setup, 'fetch_json', side_effect=self.fake_json), \
                patch.object(setup.glob, 'glob', return_value=['/dev/serial/by-id/usb-1a86-fixture']):
            return setup.inspect_setup(mode, self.env, self.root)

    def test_ui_mode_has_no_external_or_numerical_dependencies(self):
        with patch.object(setup, 'command') as command, patch.object(setup, 'fetch_json') as fetch, patch.object(setup.shutil, 'which') as which:
            report = setup.inspect_setup('ui', {}, self.root)
        self.assertFalse(any(check['status'] == 'MISSING' for check in report))
        command.assert_not_called()
        fetch.assert_not_called()
        which.assert_not_called()

    def test_chat_mode_does_not_import_the_speech_runtime(self):
        report = self.report('chat')
        self.assertFalse(any(check['name'].startswith('TTS') for check in report))
        self.assertFalse(any(setup.TTS_RUNTIME_PROBE in args for args in self.calls))
        self.assertFalse(any('--check' in args for args in self.calls))

    def test_robot_mode_uses_the_configured_speech_interpreter_and_explains_limits(self):
        self.env['DND_SPEECH_PYTHON'] = '/configured/speech/bin/python'
        self.env['DND_PHONEMIZER_PYTHON'] = '/configured/cpu/bin/python'
        report = self.report()
        probe = next(args for args in self.calls if setup.TTS_RUNTIME_PROBE in args)
        self.assertEqual(probe[0], '/configured/speech/bin/python')
        self.assertIn(['/configured/cpu/bin/python', '-I', str(setup.ROOT / 'speech/scripts/phonemize.py'),
                       '--check'], self.calls)
        self.assertEqual(next(c['status'] for c in report if c['name'] == 'CPU phonemizer'), 'PASS')
        runtime = next(check for check in report if check['name'] == 'TTS runtime')
        self.assertEqual(runtime['status'], 'PASS')
        limits = next(check for check in report if check['name'] == 'Inference limits')
        self.assertIn('does not prove', limits['detail'])
        self.assertIn('synthesis', limits['detail'])

    def test_stopped_model_is_optional_but_robot_daemon_must_be_running(self):
        report = self.report()
        self.assertFalse(any(check['status'] == 'MISSING' for check in report), report)
        statuses = {check['name']: check['status'] for check in report}
        self.assertEqual(statuses['Running model (optional)'], 'INFO')
        self.assertEqual(statuses['Existing Reachy daemon'], 'PASS')
        self.assertEqual(statuses['Speaker volume'], 'INFO')
        self.assertEqual(statuses['Speaker mute'], 'INFO')
        with patch.object(setup, 'command', side_effect=self.fake_command), patch.object(setup, 'fetch_json', side_effect=OSError('stopped')):
            report = setup.inspect_setup('robot', self.env, self.root)
        daemon = next(check for check in report if check['name'] == 'Existing Reachy daemon')
        self.assertEqual(daemon['status'], 'MISSING')

    def test_checker_never_emits_model_audio_motion_or_service_mutations(self):
        self.report()
        allowed = {('systemctl', '--user', 'list-units', '--no-pager', '--plain', '--no-legend'),
                   ('pactl', 'list', 'short', 'sinks'),
                   (str(self.root / '.venv-speech-phonemizer/bin/python'), '-I',
                    str(setup.ROOT / 'speech/scripts/phonemize.py'), '--check')}
        for args in self.calls:
            if '-c' in args:
                self.assertTrue('find_spec' in args[2] or args[2] == setup.TTS_RUNTIME_PROBE)
                self.assertNotIn('InferenceSession', args[2])
                self.assertNotIn('import kokoro', args[2])
                self.assertNotIn('import reachy_mini', args[2])
            else:
                self.assertTrue(tuple(args) in allowed or args[:2] in
                                (['pactl', 'get-sink-volume'], ['pactl', 'get-sink-mute']), args)

    def test_absent_dependencies_return_missing_with_repair_hints(self):
        (self.root / 'nemotron.gguf').unlink()
        with patch.object(setup.shutil, 'which', return_value=None), patch.object(setup, 'command', return_value=(False, 'command unavailable')), \
                patch.object(setup, 'fetch_json', side_effect=OSError('offline')), patch.object(setup.glob, 'glob', return_value=[]):
            report = setup.inspect_setup('robot', self.env, self.root)
        missing = [check for check in report if check['status'] == 'MISSING']
        self.assertTrue(missing)
        self.assertTrue(all(check.get('fix') for check in missing))
        self.assertIn('Nemotron GGUF', {check['name'] for check in missing})

    def test_subprocess_timeout_is_reported_without_hanging(self):
        with patch.object(setup.subprocess, 'run', side_effect=subprocess.TimeoutExpired('probe', 5)):
            okay, output = setup.command(['probe'], env={})
        self.assertFalse(okay)
        self.assertIn('TimeoutExpired', output)

    def test_malformed_daemon_and_model_payloads_are_readable_results(self):
        for payload in ([], None, 'unexpected'):
            with self.subTest(payload=payload), patch.object(setup, 'command', side_effect=self.fake_command), \
                    patch.object(setup, 'fetch_json', return_value=payload):
                report = setup.inspect_setup('robot', self.env, self.root)
            daemon = next(check for check in report if check['name'] == 'Existing Reachy daemon')
            self.assertEqual(daemon['status'], 'MISSING')
            self.assertIn('unavailable', daemon['detail'])

    def test_invalid_model_url_is_not_requested(self):
        self.env['DND_MODEL_URL'] = 'https://outside.example/v1'
        with patch.object(setup, 'fetch_json') as fetch, patch.object(setup, 'command', side_effect=self.fake_command):
            report = setup.inspect_setup('chat', self.env, self.root)
        fetch.assert_not_called()
        self.assertEqual(next(check for check in report if check['name'] == 'Local model URL')['status'], 'MISSING')

    def test_json_mode_and_error_exit_code(self):
        output = io.StringIO()
        with patch.object(setup, 'load_environment', side_effect=config.ConfigError('.env:2: invalid setting')), contextlib.redirect_stdout(output):
            code = setup.main(['--mode', 'chat', '--json'])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertFalse(report['ready'])
        self.assertEqual(report['mode'], 'chat')
        self.assertIn('.env:2:', report['checks'][0]['detail'])


    def test_wireless_preflight_uses_configured_robot_without_usb_or_media_streaming_dependencies(self):
        self.env.update(DND_REACHY_MODE='wireless', DND_REACHY_HOST='robot.local', DND_REACHY_PORT='9000')
        status = {'robot_name': 'reachy_mini', 'state': 'running', 'wireless_version': True,
                  'simulation_enabled': False, 'mockup_sim_enabled': False, 'backend_status': {}}
        media = {'available': True, 'released': False, 'no_media': False}
        requests = []
        def remote(target, method, path):
            requests.append((target.base_url, method, path))
            return {'/api/daemon/status': status, '/api/media/status': media,
                    '/api/update/install-source': {'version': '1.11.0', 'source': 'pypi'}}[path]
        with patch.object(setup.ReachyConnection, 'request', autospec=True, side_effect=remote), \
                patch.object(setup.glob, 'glob') as serials, \
                patch.object(setup.shutil, 'which', return_value='/fixture/bin/command') as which, \
                patch.object(setup, 'command', side_effect=self.fake_command), \
                patch.object(setup, 'fetch_json', side_effect=self.fake_json) as fetch:
            report = setup.inspect_setup('robot', self.env, self.root)
        self.assertFalse(any(check['status'] == 'MISSING' for check in report), report)
        self.assertEqual(requests, [('http://robot.local:9000', 'GET', '/api/daemon/status'),
                                    ('http://robot.local:9000', 'GET', '/api/media/status'),
                                    ('http://robot.local:9000', 'GET', '/api/update/install-source')])
        serials.assert_not_called()
        self.assertFalse(any(args[0] in {'pactl', 'paplay', 'amixer'} for args in self.calls))
        self.assertFalse(any(call.args[0] in {'pactl', 'paplay', 'amixer'} for call in which.call_args_list))
        self.assertTrue(all(call.args[0].endswith('/models') for call in fetch.call_args_list))
        self.assertTrue(any(setup.TTS_RUNTIME_PROBE in args for args in self.calls))
        self.assertTrue(any(setup.WIRELESS_SDK_PROBE in args for args in self.calls))
        self.assertFalse(any('gi' in args or 'Gst' in args for args in self.calls))
        limits = next(check for check in report if check['name'] == 'Wireless check limits')
        self.assertIn('without checking for or applying updates', limits['detail'])

    def test_invalid_wireless_settings_never_request_a_robot(self):
        for key, value in (('DND_REACHY_MODE', 'discovery'), ('DND_REACHY_HOST', 'http://other/api'),
                           ('DND_REACHY_PORT', '65536')):
            with self.subTest(key=key):
                self.env.update(DND_REACHY_MODE='wireless', DND_REACHY_HOST='robot.local', DND_REACHY_PORT='8000')
                self.env[key] = value
                with patch.object(setup.ReachyConnection, 'request') as remote:
                    report = self.report()
                remote.assert_not_called()
                self.assertEqual(next(item for item in report if item['name'] == 'Reachy connection setting')['status'], 'MISSING')

    def test_wireless_robot_unavailable_has_actionable_result_without_usb_fallback(self):
        self.env['DND_REACHY_MODE'] = 'wireless'
        with patch.object(setup.ReachyConnection, 'request', side_effect=setup.ReachyConnectionError('Offline')):
            report = self.report()
        daemon = next(item for item in report if item['name'] == 'Wireless Reachy daemon')
        self.assertEqual(daemon['status'], 'MISSING')
        self.assertIn('wireless-setup.md', daemon['fix'])
        self.assertFalse(any(item['name'] == 'Reachy USB speaker' for item in report))

    def test_usb_preflight_does_not_require_the_new_wireless_sdk(self):
        with patch.object(setup.ReachyConnection, 'request') as remote:
            report = self.report()
        remote.assert_not_called()
        self.assertFalse(any(setup.WIRELESS_SDK_PROBE in args for args in self.calls))
        self.assertEqual(next(item for item in report if item['name'] == 'Existing Reachy daemon')['status'], 'PASS')


    def save_external_output(self):
        self.root.joinpath('runtime').mkdir(exist_ok=True)
        identity = 'usb:' + 'a' * 64
        self.root.joinpath('runtime/audio-output.json').write_text(json.dumps({'version': 1, 'selected': identity}))
        return {'id': identity, 'kind': 'usb', 'sink': 'alsa_output.usb-Fixture_Speaker-00.analog-stereo'}

    def test_lite_with_external_usb_checks_robot_but_does_not_require_reachy_audio_sink(self):
        selected = self.save_external_output()
        with patch.object(setup.audio_output, 'selected_output', return_value=selected) as resolve:
            report = self.report()
        resolve.assert_called_once_with()
        statuses = {item['name']: item['status'] for item in report}
        self.assertEqual(statuses['Selected USB speaker'], 'PASS')
        self.assertEqual(statuses['Existing Reachy daemon'], 'PASS')
        self.assertEqual(statuses['USB serial candidate'], 'PASS')
        self.assertNotIn('Reachy USB speaker', statuses)
        self.assertNotIn('amixer', statuses)
        self.assertIn(['pactl', 'get-sink-volume', selected['sink']], self.calls)
        self.assertFalse(any(args[:4] == ['pactl', 'list', 'short', 'sinks'] for args in self.calls))

    def test_wireless_external_usb_requires_local_tools_but_not_robot_media(self):
        selected = self.save_external_output()
        self.env['DND_REACHY_MODE'] = 'wireless'
        daemon = {'robot_name': 'reachy_mini', 'state': 'running', 'wireless_version': True,
                  'simulation_enabled': False, 'mockup_sim_enabled': False,
                  'backend_status': {}, 'no_media': True, 'media_released': True}
        requests = []
        def remote(method, path):
            requests.append((method, path))
            return {'/api/daemon/status': daemon,
                    '/api/update/install-source': {'version': '1.11.0', 'source': 'pypi'}}[path]
        with patch.object(setup.audio_output, 'selected_output', return_value=selected), \
                patch.object(setup.ReachyConnection, 'request', side_effect=remote):
            report = self.report()
        self.assertFalse(any(item['status'] == 'MISSING' for item in report), report)
        statuses = {item['name']: item['status'] for item in report}
        self.assertEqual(statuses['paplay'], 'PASS')
        self.assertEqual(statuses['pactl'], 'PASS')
        self.assertEqual(statuses['Wireless Reachy daemon'], 'PASS')
        self.assertNotIn('USB serial candidate', statuses)
        self.assertEqual(requests, [('GET', '/api/daemon/status'), ('GET', '/api/update/install-source')])

    def test_missing_saved_usb_is_a_failed_check_without_fallback(self):
        self.save_external_output()
        before = self.root.joinpath('runtime/audio-output.json').read_bytes()
        with patch.object(setup.audio_output, 'selected_output', side_effect=setup.audio_output.OutputError('Speaker unplugged')):
            report = self.report()
        missing = next(item for item in report if item['name'] == 'Selected USB speaker')
        self.assertEqual(missing['status'], 'MISSING')
        self.assertIn('No fallback', missing['fix'])
        self.assertEqual(self.root.joinpath('runtime/audio-output.json').read_bytes(), before)
        self.assertFalse(any(item['name'] == 'Reachy USB speaker' for item in report))

    def test_broken_selection_file_is_reported_without_a_replacement_write(self):
        self.root.joinpath('runtime').mkdir()
        path = self.root / 'runtime/audio-output.json'
        path.write_text('broken-json')
        report = self.report()
        self.assertEqual(next(item for item in report if item['name'] == 'Speech output')['status'], 'MISSING')
        self.assertEqual(path.read_text(), 'broken-json')


    def test_wireless_19_preflight_reads_status_version_and_rejects_sdk_mismatch(self):
        self.env.update(DND_REACHY_MODE='wireless', DND_REACHY_HOST='robot.local')
        status = {'version': '1.9.0', 'robot_name': 'reachy_mini', 'state': 'running',
                  'wireless_version': True, 'simulation_enabled': False, 'mockup_sim_enabled': False,
                  'backend_status': {'ready': False, 'error': None}}
        media = {'available': True, 'released': False, 'no_media': False}
        for sdk_version, expected in (('1.9.0', 'PASS'), ('1.11.0', 'MISSING')):
            requests = []
            def remote(target, method, path):
                requests.append((method, path))
                return {'/api/daemon/status': status, '/api/media/status': media}[path]
            def probe(args, **kwargs):
                if setup.WIRELESS_SDK_PROBE in args:
                    return True, json.dumps({'version': sdk_version, 'ws_client': True,
                                             'missing': [], 'native_bindings': True})
                return self.fake_command(args, **kwargs)
            with self.subTest(sdk=sdk_version), \
                    patch.object(setup.ReachyConnection, 'request', autospec=True, side_effect=remote), \
                    patch.object(setup, 'command', side_effect=probe), \
                    patch.object(setup, 'fetch_json', side_effect=self.fake_json):
                report = setup.inspect_setup('robot', self.env, self.root)
            self.assertEqual(next(c for c in report if c['name'] == 'Wireless Reachy daemon')['status'], expected)
            self.assertEqual(requests, [('GET', '/api/daemon/status'), ('GET', '/api/media/status')])


class WirelessSDKTests(unittest.TestCase):
    def test_sdk_probe_requires_pinned_version_and_control_symbols(self):
        good = {'version': '1.11.0', 'ws_client': True, 'missing': [], 'native_bindings': True}
        for payload, ready in ((good, True), ({**good, 'version': '1.9.0'}, True), ({**good, 'version': '1.3.1'}, False),
                               ({**good, 'version': '1.12.0'}, False), ({**good, 'ws_client': False}, False),
                               ({**good, 'missing': ['GotoTaskRequest']}, False), ({**good, 'native_bindings': False}, False),
                               ({'error': 'PackageNotFoundError'}, False), ([], False)):
            with self.subTest(payload=payload), patch.object(setup, 'command', return_value=(True, json.dumps(payload))):
                okay, detail = setup.inspect_wireless_sdk('/configured/python', {})
            self.assertEqual(okay, ready)
            self.assertIn(payload.get('version', '1.11.0') if isinstance(payload, dict) else '1.11.0', detail)

    def test_probe_imports_native_bindings_and_sdk_without_constructing_clients(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / 'reachy_mini'
            (package / 'io').mkdir(parents=True)
            (package / '__init__.py').write_text('# The probe may import the SDK, but must not construct its clients.\n')
            gi = root / 'gi'
            gi.mkdir()
            (gi / '__init__.py').write_text('def require_version(name, version): pass\n')
            (gi / 'repository.py').write_text('GLib = object()\n')
            (package / 'io/ws_client.py').write_text('class WSClient:\n    def __init__(self, host="localhost", port=8000):\n        raise AssertionError("no connection")\n')
            names = ('GotoTaskRequest', 'SetFullTargetCmd', 'SetTorqueCmd', 'SetAutomaticBodyYawCmd', 'SetVolumeCmd')
            (package / 'io/protocol.py').write_text('\n'.join('class ' + name + ': pass' for name in names))
            distribution = root / 'reachy_mini-1.11.0.dist-info'
            distribution.mkdir()
            (distribution / 'METADATA').write_text('Metadata-Version: 2.1\nName: reachy-mini\nVersion: 1.11.0\n')
            result = subprocess.run([sys.executable, '-S', '-c', setup.WIRELESS_SDK_PROBE],
                                    env={**os.environ, 'PYTHONPATH': str(root)}, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'version': '1.11.0', 'ws_client': True, 'missing': [], 'native_bindings': True})


class TTSRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.payload = synthesis_report()

    def probe(self, provider='cuda', payload=None):
        with patch.object(setup, 'command', return_value=(True, json.dumps(self.payload if payload is None else payload))):
            return setup.inspect_tts_runtime('/configured/python', provider, {'PATH': '/fixture'})

    def test_cuda_runtime_reports_versions_and_providers(self):
        okay, detail = self.probe()
        self.assertTrue(okay)
        for expected in ('ONNX Runtime 1.24.0', 'direct Kokoro adapter', 'CUDAExecutionProvider'):
            self.assertIn(expected, detail)

    def test_cpu_runtime_requires_explicit_cpu_setting(self):
        self.payload['distributions'].update(onnxruntime='1.24.0', **{'onnxruntime-gpu': None})
        self.payload['providers'] = ['CPUExecutionProvider']
        okay, detail = self.probe('cpu')
        self.assertTrue(okay, detail)
        okay, detail = self.probe('cuda')
        self.assertFalse(okay)
        self.assertIn('CUDAExecutionProvider is required', detail)

    def test_registered_cuda_does_not_replace_required_cpu_provider(self):
        self.payload['providers'] = ['CUDAExecutionProvider']
        okay, detail = self.probe('cpu')
        self.assertFalse(okay)
        self.assertIn('CPUExecutionProvider is required', detail)

    def test_conflicting_runtime_distributions_fail_even_when_cuda_is_registered(self):
        self.payload['distributions']['onnxruntime'] = '1.23.0'
        okay, detail = self.probe()
        self.assertFalse(okay)
        self.assertIn('Both onnxruntime and onnxruntime-gpu', detail)
        self.assertIn('overwrite', detail)
        self.payload['error'] = 'ImportError: incompatible shared module'
        okay, detail = self.probe()
        self.assertFalse(okay)
        self.assertIn('Both onnxruntime and onnxruntime-gpu', detail)
        self.assertIn('could not be imported', detail)

    def test_pronunciation_packages_are_rejected_in_synthesis_environment(self):
        for name in ('kokoro-onnx', 'phonemizer-fork', 'espeakng-loader'):
            with self.subTest(package=name):
                payload = synthesis_report()
                payload['distributions'][name] = '1.0'
                okay, detail = self.probe(payload=payload)
                self.assertFalse(okay)
                self.assertIn(name, detail)

    def test_native_runtime_import_failure_is_readable(self):
        del self.payload['providers']
        del self.payload['version']
        self.payload['error'] = 'ImportError: libonnxruntime_providers_shared.so unavailable'
        okay, detail = self.probe()
        self.assertFalse(okay)
        self.assertIn('could not be imported', detail)
        self.assertIn('ImportError', detail)

    def test_malformed_json_or_payload_is_a_failed_check(self):
        malformed = ('not-json', '[]', 'null', '{}',
                     json.dumps({**self.payload, 'providers': 'CUDAExecutionProvider'}),
                     json.dumps({**self.payload, 'version': 123}),
                     json.dumps({**self.payload, 'distributions': {}}),
                     json.dumps({**self.payload, 'distributions': []}),
                     json.dumps({**self.payload, 'error': {}}))
        for output in malformed:
            with self.subTest(output=output), patch.object(setup, 'command', return_value=(True, output)):
                okay, detail = setup.inspect_tts_runtime('/configured/python', 'cuda', {})
            self.assertFalse(okay)
            self.assertIn('invalid JSON or an incomplete report', detail)

    def test_probe_timeout_and_missing_interpreter_are_readable(self):
        for error in (subprocess.TimeoutExpired('speech probe', 10), FileNotFoundError('speech python missing')):
            with self.subTest(error=type(error).__name__), patch.object(setup.subprocess, 'run', side_effect=error) as run:
                okay, detail = setup.inspect_tts_runtime('/configured/python', 'cuda', {'PATH': '/fixture'})
            self.assertFalse(okay)
            self.assertIn(type(error).__name__, detail)
            self.assertEqual(run.call_args.args[0], ['/configured/python', '-c', setup.TTS_RUNTIME_PROBE])
            self.assertEqual(run.call_args.kwargs['timeout'], 10)
            self.assertNotIn('shell', run.call_args.kwargs)

    def test_probe_program_reads_fixture_metadata_without_creating_a_session(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # This importable stub raises if the probe tries to perform inference.
            (root / 'onnxruntime.py').write_text(
                '__version__ = "fixture-ort"\n'
                'def get_available_providers():\n'
                '    return ["CUDAExecutionProvider", "CPUExecutionProvider"]\n'
                'def InferenceSession(*args, **kwargs):\n'
                '    raise AssertionError("preflight must not create a session")\n')
            for package, version in self.payload['distributions'].items():
                if version is None:
                    continue
                distribution = root / (package.replace('-', '_') + '-' + version + '.dist-info')
                distribution.mkdir()
                (distribution / 'METADATA').write_text(f'Metadata-Version: 2.1\nName: {package}\nVersion: {version}\n')
            # -S isolates the fixture from this machine's installed GPU packages.
            result = subprocess.run([sys.executable, '-S', '-c', setup.TTS_RUNTIME_PROBE],
                                    env={**os.environ, 'PYTHONPATH': str(root)}, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['version'], 'fixture-ort')
        self.assertEqual(data['providers'], ['CUDAExecutionProvider', 'CPUExecutionProvider'])
        self.assertEqual(data['distributions'], self.payload['distributions'])


if __name__ == '__main__':
    unittest.main()
