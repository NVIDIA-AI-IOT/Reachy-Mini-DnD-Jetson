#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read-only dependency checks. Never loads models, plays audio, or moves Reachy."""
from __future__ import annotations

import argparse
import glob
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import urlopen

from config import ConfigError, ROOT, load_environment

# Running this file directly puts scripts/, rather than the checkout, on sys.path.
sys.path.insert(0, str(ROOT))
from speech import output as audio_output
from speech.phonemizer import cpu_environment, default_python
from speech.connection import (ReachyConnection, ReachyConfigError,
                               ReachyConnectionError, validate_wireless_daemon,
                               SUPPORTED_WIRELESS_VERSIONS, read_wireless_install_source,
                               wireless_daemon_version)


def command(args, *, env, timeout=5):
    """Bounded, shell-free probes with errors returned as ordinary check results."""
    try:
        result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=timeout)
        return result.returncode == 0, result.stdout.strip() or result.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f'{type(exc).__name__}: {exc}'


def fetch_json(url):
    with urlopen(url, timeout=2) as response:
        return json.load(response)


# Import the runtime only, never create an inference session or import Kokoro/the SDK.
# Distribution metadata matters: CPU and GPU wheels overwrite the same module.
TTS_RUNTIME_PROBE = """
import importlib.metadata as metadata
import json

def version(name):
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None

result = {"distributions": {name: version(name) for name in
          ("onnxruntime", "onnxruntime-gpu", "kokoro-onnx", "phonemizer-fork", "espeakng-loader")}}
try:
    import onnxruntime as ort
    result.update(version=ort.__version__, providers=ort.get_available_providers())
except Exception as exc:
    result["error"] = type(exc).__name__ + ": " + str(exc)
print(json.dumps(result))
"""


def inspect_tts_runtime(executable, provider, env):
    """Bounded import/provider check; advertised CUDA support is not synthesis proof."""
    okay, output = command([str(executable), '-c', TTS_RUNTIME_PROBE], env=env, timeout=10)
    if not okay:
        return False, 'Speech runtime probe failed: ' + output[:240]
    try:
        data = json.loads(output)
        if not isinstance(data, dict):
            raise ValueError('expected an object')
        distributions = data['distributions']
        if not isinstance(distributions, dict) or any(
                name not in distributions or
                (distributions[name] is not None and
                 (not isinstance(distributions[name], str) or not distributions[name]))
                for name in ('onnxruntime', 'onnxruntime-gpu', 'kokoro-onnx', 'phonemizer-fork', 'espeakng-loader')):
            raise ValueError('invalid distribution versions')
        conflict = ('Both onnxruntime and onnxruntime-gpu distributions are installed; '
                    'they share and can overwrite the same Python module.') if (
                        distributions['onnxruntime'] and distributions['onnxruntime-gpu']) else ''
        if 'error' in data:
            if not isinstance(data['error'], str):
                raise ValueError('invalid import error')
            return False, 'ONNX Runtime could not be imported: ' + data['error'][:240] + (' ' + conflict if conflict else '')
        version, providers = data['version'], data['providers']
        if not isinstance(version, str) or not version or not isinstance(providers, list) or not all(
                isinstance(name, str) and name for name in providers):
            raise ValueError('invalid runtime version/providers')
    except (ValueError, KeyError, TypeError):
        return False, 'Speech runtime probe returned invalid JSON or an incomplete report.'

    detail = (f'ONNX Runtime {version}; direct Kokoro adapter; '
              f'registered providers: {", ".join(providers) or "none"}.')
    issues = [conflict] if conflict else []
    forbidden = [name for name in ('kokoro-onnx', 'phonemizer-fork', 'espeakng-loader') if distributions[name]]
    if forbidden:
        issues.append('Pronunciation packages must not be installed in the synthesis environment: ' + ', '.join(forbidden))
    required = {'cuda': 'CUDAExecutionProvider', 'cpu': 'CPUExecutionProvider'}[provider]
    if required not in providers:
        issues.append(f'{required} is required for DND_TTS_PROVIDER={provider} but is not registered.')
    return not issues, detail + (' ' + ' '.join(issues) if issues else '')


def inspect_phonemizer(executable):
    helper = ROOT / 'speech/scripts/phonemize.py'
    okay, output = command([str(executable), '-I', str(helper), '--check'],
                           env=cpu_environment(), timeout=15)
    try:
        result = json.loads(output)
        audit = result['audit']
        ready = (okay and result.get('event') == 'ready' and audit['role'] == 'phonemizer'
                 and audit['forbidden_modules'] == [] and audit['forbidden_libraries'] == []
                 and 'phonemizer' in audit['modules'] and 'espeakng_loader' in audit['modules']
                 and any('libespeak' in path for path in audit['libraries']))
    except (ValueError, TypeError, KeyError):
        ready = False
    return ready, ('Separate CPU pronunciation process loaded eSpeak without CUDA.' if ready else
                   'CPU pronunciation check failed: ' + output[:240])


# Validate native bindings and the actual control imports, without constructing
# any SDK client, media manager, model or robot connection.
WIRELESS_SDK_PROBE = """
import importlib.metadata as metadata
import inspect
import json

result = {}
try:
    result["version"] = metadata.version("reachy-mini")
    if result["version"] not in ("1.9.0", "1.11.0"):
        raise RuntimeError("wrong SDK version")
    import gi
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib
    from reachy_mini.io.ws_client import WSClient
    from reachy_mini.io.protocol import (GotoTaskRequest, SetFullTargetCmd, SetTorqueCmd,
                                        SetAutomaticBodyYawCmd, SetVolumeCmd)
    result["ws_client"] = {"host", "port"}.issubset(inspect.signature(WSClient).parameters)
    result["missing"] = []
    result["native_bindings"] = GLib is not None
except Exception as exc:
    result["error"] = type(exc).__name__
print(json.dumps(result))
"""


def _wireless_sdk_report(executable, env):
    okay, output = command([str(executable), '-c', WIRELESS_SDK_PROBE], env=env, timeout=10)
    try:
        data = json.loads(output) if okay else {}
        ready = (isinstance(data, dict) and data.get('version') in SUPPORTED_WIRELESS_VERSIONS
                 and data.get('ws_client') is True and data.get('native_bindings') is True
                 and data.get('missing') == [] and not data.get('error'))
    except (ValueError, TypeError):
        data, ready = {}, False
    version = data.get('version', 'not available') if isinstance(data, dict) else 'not available'
    if ready:
        return True, f'Reachy Mini SDK {version}; native GLib bindings and explicit-host WebSocket control imports are available; no robot client was created.', version
    return False, f'Reachy Mini SDK {version}; wireless mode requires a separate SDK 1.9.0 or 1.11.0 environment matching the daemon, native GLib bindings and its WebSocket control API.', None


def inspect_wireless_sdk(executable, env):
    okay, detail, _ = _wireless_sdk_report(executable, env)
    return okay, detail


def inspect_setup(mode, env, root=ROOT):
    checks = []

    def add(name, passed=None, detail='', fix=''):
        checks.append({'name': name, 'status': 'INFO' if passed is None else 'PASS' if passed else 'MISSING',
                       'detail': detail, **({'fix': fix} if passed is False and fix else {})})

    def file_check(name, path, fix, executable=False):
        path = Path(path)
        okay = path.is_file() and (not executable or os.access(path, os.X_OK))
        add(name, okay, str(path), fix)
        return okay

    def tool(name, fix):
        path = shutil.which(name, path=env.get('PATH', os.defpath))
        add(name, bool(path), path or 'Command not found.', fix)
        return bool(path)

    def setting(name, default):
        return env.get(name) or default

    def python_packages(name, executable, modules):
        if not file_check(name, executable, f'Fix the configured {name} path or install its documented environment.', True):
            return
        # Top-level find_spec does not import SDKs or create an ONNX/CUDA session.
        script = ('import importlib.util,json,sys; '
                  'print(json.dumps({"version":list(sys.version_info[:3]),'
                  '"missing":[m for m in sys.argv[1:] if importlib.util.find_spec(m) is None]}))')
        okay, output = command([str(executable), '-c', script, *modules], env=env)
        try:
            data = json.loads(output) if okay else {}
            missing = data.get('missing', modules)
            version = data.get('version', [])
            compatible = tuple(version) >= (3, 10)
        except (ValueError, TypeError, AttributeError):
            missing, version, compatible = modules, [], False
        add(name + ' packages', okay and not missing and compatible,
            ('Python ' + '.'.join(map(str, version)) + '; dependency locations found: ' + ', '.join(modules))
            if okay and not missing and compatible else f'Missing or unusable: {", ".join(missing)}. {output[:240]}',
            'Follow docs/jetson-setup.md for the matching environment; package presence does not prove inference works.')

    add('Python', sys.version_info >= (3, 10), sys.version.split()[0], 'Use Python 3.10 or newer; 3.12 is tested.')
    for name in ('app.py', 'engine.py', 'hermes/narrator.py', 'speech/audio.py', 'speech/connection.py', 'speech/output.py', 'static/index.html',
                 'static/app.js', 'static/style.css', 'static/adventure-map.js', 'static/adventure-map.css',
                 'static/observer.js', 'static/observer.css', 'hermes/dashboard.py',
                 'hermes/session_history.py', 'hermes/game_skills.py', 'guardrails/observer.py',
                 'guardrails/content.py', 'guardrails/output.py',
                 'hermes/skills/dnd-respectful-play/SKILL.md',
                 'hermes/skills/dnd-conversation/SKILL.md', 'hermes/skills/dnd-action-rules/SKILL.md',
                 'hermes/skills/dnd-narration/SKILL.md', 'hermes/skills/reachy-capabilities/SKILL.md'):
        file_check('App file', root / name, 'Use a complete checkout of this repository.')
    if mode == 'ui':
        add('UI preview', detail='No model, robot, NumPy, or systemd is required. Use the scripted preview command in README.md.')
        return checks

    # These modes check the Linux service launcher as well as component dependencies.
    for name in ('systemctl', 'systemd-run', 'curl'):
        tool(name, 'Use the documented Jetson/Ubuntu host with systemd user services and curl installed.')
    okay, output = command(['systemctl', '--user', 'list-units', '--no-pager', '--plain', '--no-legend'], env=env)
    add('User service manager', okay, 'User systemd session is reachable.' if okay else output[:240],
        'Run from the logged-in Jetson user session; see docs/jetson-setup.md.')
    hermes_dir = Path(setting('DND_HERMES_DIR', '/home/jetson/.hermes/hermes-agent'))
    file_check('Nemotron GGUF', setting('DND_MODEL_PATH', '/home/jetson/models/NVIDIA-Nemotron-3.5-Bolt-E4B-GGUF/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf'),
               'Download and verify the pinned GGUF in docs/jetson-setup.md; set DND_MODEL_PATH.')
    file_check('llama-server', setting('DND_LLAMA_SERVER', '/home/jetson/reachy2/.build/llama.cpp-cuda13/bin/llama-server'),
               'Build the documented Jetson CUDA llama.cpp version; set DND_LLAMA_SERVER.', True)
    file_check('Hermes entry point', hermes_dir / 'run_agent.py', 'Install the documented Hermes checkout; set DND_HERMES_DIR.')
    file_check('Hermes agent initializer', hermes_dir / 'agent/agent_init.py', 'Use the tested Hermes revision in docs/jetson-setup.md.')
    viewer_bundle = hermes_dir / 'hermes_cli/web_dist'
    try:
        viewer_marker = json.loads((viewer_bundle / 'reachy-game-viewer.json').read_text())
    except (OSError, ValueError):
        viewer_marker = None
    viewer_ready = (viewer_bundle / 'index.html').is_file() and viewer_marker == {
        'version': 1, 'hermes_revision': 'b3aa561faffd64f05436e429a6415d175e534ec9'}
    try:
        native_marker = json.loads((viewer_bundle / 'hermes-native-dashboard.json').read_text())
    except (OSError, ValueError):
        native_marker = None
    native_ready = (viewer_bundle / 'index.html').is_file() and native_marker == {
        'version': 1, 'hermes_revision': 'b3aa561faffd64f05436e429a6415d175e534ec9'}
    add('Hermes observer assets', detail=('Original Hermes dashboard bundle is installed; the OpenShell native service supplies authentication and APIs.'
        if native_ready else 'Optional read-only game viewer is installed.' if viewer_ready
        else 'Build the original dashboard with hermes/scripts/build-dashboard.sh --native; see docs/reference.md#hermes-dashboard-and-openshell-observer.'))
    python_packages('DND_HERMES_PYTHON', setting('DND_HERMES_PYTHON', str(hermes_dir / 'venv/bin/python')),
                    ['openai', 'httpx', 'yaml'])
    port = setting('DND_MODEL_PORT', '8081')
    url = setting('DND_MODEL_URL', f'http://127.0.0.1:{port}/v1').rstrip('/')
    try:
        parsed = urlsplit(url)
        valid_url = parsed.scheme == 'http' and parsed.hostname in {'127.0.0.1', 'localhost', '::1'} and (parsed.port is None or 0 < parsed.port <= 65535)
        valid_port = 0 < int(port) <= 65535
    except ValueError:
        valid_url = valid_port = False
    add('Local model URL', valid_url and valid_port, url,
        'Use the documented loopback URL and a numeric DND_MODEL_PORT between 1 and 65535.')
    if valid_url and valid_port:
        try:
            models = fetch_json(url + '/models')
            expected = setting('DND_MODEL_NAME', 'nemotron-3.5-bolt-e4b-q4km')
            active = any(item.get('id') == expected for item in models.get('data', []))
            add('Running model (optional)', detail=f'{expected} is available.' if active else
                'The endpoint responds, but the expected model is not listed. Check the alias before playing.')
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            add('Running model (optional)', detail=f'Not reachable yet ({type(exc).__name__}); scripts/start.sh can start it.')
    if mode == 'chat':
        add('Chat mode', detail='Use DND_SPEECH=0 for chat without Reachy. No inference has been run by this check.')
        return checks

    try:
        connection = ReachyConnection.from_env(env)
    except ReachyConfigError as exc:
        add('Reachy connection setting', False, str(exc),
            'Set DND_REACHY_MODE to usb or wireless; wireless HOST must be a hostname/IP and PORT a number from 1 to 65535.')
        return checks
    add('Reachy connection setting', True, connection.mode + ' · ' + connection.base_url)

    source = Path(setting('DND_REACHY_SOURCE', '/home/jetson/src/reachy-mini-jetson-assistant'))
    add('Reachy assistant checkout', source.is_dir(), str(source), 'Clone and set up the pinned upstream assistant; set DND_REACHY_SOURCE.')
    for asset in ('kokoro-v1.0.onnx', 'voices-v1.0.bin'):
        file_check('Kokoro asset', source / 'voices' / asset, 'Download Kokoro assets using the upstream Reachy assistant setup.')
    speech_python = setting('DND_SPEECH_PYTHON', str(root / '.venv-speech/bin/python'))
    python_packages('DND_SPEECH_PYTHON', speech_python,
                    ['onnxruntime', 'reachy_mini', 'numpy', 'scipy', 'huggingface_hub'])
    phonemizer_python = setting('DND_PHONEMIZER_PYTHON', '') or default_python(speech_python)
    okay, detail = inspect_phonemizer(phonemizer_python)
    add('CPU phonemizer', okay, detail, 'Install the separate CPU environment from docs/speech-setup.md; set DND_PHONEMIZER_PYTHON.')
    provider = setting('DND_TTS_PROVIDER', 'cuda')
    add('TTS provider setting', provider in {'cuda', 'cpu'}, provider, 'Set DND_TTS_PROVIDER=cuda (tested Jetson runtime) or cpu.')
    if provider in {'cuda', 'cpu'}:
        okay, detail = inspect_tts_runtime(speech_python, provider, env)
        add('TTS runtime', okay, detail,
            'Use the matching Jetson speech environment in docs/speech-setup.md. '
            'Keep only one ONNX Runtime distribution; do not install a generic GPU wheel over the Jetson wheel.')
    add('Inference limits', detail='Registered providers and package metadata were checked without creating an inference session. '
        'Provider listing does not prove CUDA compatibility or synthesis; model integrity, voice synthesis, audio, and motion are not exercised.')
    add('Recorded gestures', detail='The SDK uses pollen-robotics/reachy-mini-emotions-library. Cache its recordings during Reachy setup for offline playback.')
    try:
        output_id = audio_output.selection_id()
        add('Speech output', True, 'Reachy Mini' if output_id == 'reachy' else 'Selected Jetson USB speaker')
    except audio_output.OutputError as exc:
        output_id = None
        add('Speech output', False, str(exc), 'Open Sound → Speaker in the game and select an output again.')
    external_output = output_id is not None and output_id != 'reachy'
    require_reachy_audio = output_id == 'reachy'
    if external_output:
        for name in ('paplay', 'pactl'):
            tool(name, 'Install pulseaudio-utils on the Jetson for a selected external USB speaker.')
        try:
            selected = audio_output.selected_output()
            if selected.get('kind') != 'usb':
                raise audio_output.OutputError('Speaker selection changed during this check; run preflight again.')
            add('Selected USB speaker', True, 'The saved USB output is connected.')
            for operation, label in (('get-sink-volume', 'Speaker volume'), ('get-sink-mute', 'Speaker mute')):
                okay, detail = command(['pactl', operation, selected['sink']], env=env)
                add(label, detail=detail if okay else 'Could not read the selected output; check Sound in the UI.')
        except audio_output.OutputError as exc:
            add('Selected USB speaker', False, str(exc),
                'Reconnect the saved USB speaker, or use Sound → Speaker → Refresh and choose a connected output. No fallback is selected.')
        add('USB output routing', detail='Only the selected sink is used. PipeWire honors per-stream no-fallback flags; '
            'native PulseAudio can reroute an already playing stream after unplugging. Do not unplug during a reply.')
    if connection.mode == 'wireless':
        okay, detail, sdk_version = _wireless_sdk_report(speech_python, env)
        add('Wireless SDK', okay, detail,
            'Use a separate SDK 1.9.0 or 1.11.0 speech environment matching the robot in docs/wireless-setup.md; leave the working Lite environment unchanged.')
        try:
            daemon = connection.request('GET', '/api/daemon/status')
            media = connection.request('GET', '/api/media/status') if require_reachy_audio else None
            installed = read_wireless_install_source(connection, daemon)
            validate_wireless_daemon(daemon, media, installed, require_media=require_reachy_audio, sdk_version=sdk_version)
            daemon_version = wireless_daemon_version(daemon, installed)
            add('Wireless Reachy daemon', True,
                f'{connection.base_url}: real wireless robot running daemon {daemon_version}; '
                + ('robot audio available.' if require_reachy_audio else 'speech uses the selected host output.'))
        except ReachyConnectionError as exc:
            add('Wireless Reachy daemon', False, str(exc),
                'Check the configured robot address and Wi-Fi, enable its daemon media, and close apps that have released it. See docs/wireless-setup.md.')
        add('Wireless check limits', detail='SDK imports, native bindings, daemon status and installed version were checked without checking for or applying updates. '
            'No WAV was uploaded, no audio played, and no movement or speaker-volume change was requested.')
        return checks

    if require_reachy_audio:
        for name in ('paplay', 'pactl', 'amixer'):
            tool(name, 'Install pulseaudio-utils (paplay/pactl) and alsa-utils (amixer) on the Jetson.')
        okay, output = command(['pactl', 'list', 'short', 'sinks'], env=env)
        sinks = [line.split()[1] for line in output.splitlines() if len(line.split()) > 1 and 'Reachy_Mini_Audio' in line.split()[1]] if okay else []
        add('Reachy USB speaker', bool(sinks), sinks[0] if sinks else (output[:240] or 'No Reachy Mini audio sink found.'),
            'Connect Reachy USB and check the desktop audio session; see docs/jetson-setup.md.')
        if sinks:
            okay, output = command(['pactl', 'get-sink-volume', sinks[0]], env=env)
            add('Speaker volume', detail=output if okay else 'Volume could not be read; use the UI volume control.')
            okay, output = command(['pactl', 'get-sink-mute', sinks[0]], env=env)
            add('Speaker mute', detail=(output if okay else 'Mute status unavailable.') + ' A muted/0% speaker is not a setup failure; increase Reachy volume in the UI to hear it.')
    serials = sorted(set(glob.glob('/dev/serial/by-id/*1a86*') + glob.glob('/dev/serial/by-id/*Reachy*')))
    add('USB serial candidate', bool(serials), ', '.join(serials) or 'No matching USB serial device found.',
        'Connect the powered Reachy Mini Lite USB cable. Check upstream udev/dialout setup; do not start a second daemon.')
    add('USB identity', detail='USB serial candidates alone cannot prove robot identity; the daemon check below confirms its configured robot name.')
    try:
        daemon = fetch_json('http://127.0.0.1:8000/api/daemon/status')
        ready = (daemon.get('robot_name') == 'reachy_mini' and daemon.get('state') == 'running'
                 and not daemon.get('simulation_enabled') and not daemon.get('mockup_sim_enabled')
                 and not daemon.get('error') and not (daemon.get('backend_status') or {}).get('error'))
        add('Existing Reachy daemon', ready,
            f'Robot: {daemon.get("robot_name")}; state: {daemon.get("state")}; version: {daemon.get("version")}.',
            'Start the real Reachy daemon through the upstream assistant setup. This demo never spawns one.')
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        add('Existing Reachy daemon', False, f'127.0.0.1:8000 status unavailable ({type(exc).__name__}).',
            'Start the existing Reachy daemon using docs/jetson-setup.md; avoid running two daemons.')
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('ui', 'chat', 'robot'), default='robot')
    parser.add_argument('--json', action='store_true', help='Print a machine-readable report.')
    args = parser.parse_args(argv)
    try:
        checks = inspect_setup(args.mode, load_environment())
    except ConfigError as exc:
        checks = [{'name': '.env', 'status': 'MISSING', 'detail': str(exc),
                   'fix': 'Use one quoted or unquoted DND_NAME=value per line; see .env.example.'}]
    okay = all(check['status'] != 'MISSING' for check in checks)
    if args.json:
        print(json.dumps({'mode': args.mode, 'ready': okay, 'checks': checks}, indent=2))
    else:
        print(f'Reachy D&D setup — {args.mode} (read-only)')
        for check in checks:
            print(f'{check["status"]:7} {check["name"]}: {check["detail"]}')
            if check.get('fix'):
                print(f'        Fix: {check["fix"]}')
        print('Prerequisite checks passed.' if okay else 'Some prerequisites are missing; follow the fixes above.')
    return 0 if okay else 1


if __name__ == '__main__':
    raise SystemExit(main())
