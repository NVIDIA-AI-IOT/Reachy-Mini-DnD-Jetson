#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check real Hermes/bridge compatibility using a fake local model and no hardware.

Runs the installed Hermes worker for narration and interpretation. No Nemotron model,
robot, TTS worker or application service is started. Reports use fixture game text.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from guardrails.bridge import Bridge, make_server

MODEL = 'nemotron-3.5-bolt-e4b-q4km'
REPLY = 'Adi raises a shield, safely blocking the gate’s darts.'
DECISION = {'kind': 'reply', 'text': 'The locked gate blocks the keep.',
            'label': '', 'skill': '', 'difficulty': '', 'goal': ''}


class RecordingBridge(Bridge):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.received = []

    def model_payload(self, body):
        self.received.append(body)
        return super().model_payload(body)


class FakeModel(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == '/v1/models':
                    return self.reply(200, {'object': 'list', 'data': [{'id': MODEL, 'object': 'model', 'owned_by': 'fixture'}]})
                return self.reply(404, {'error': 'Fake model route not found.'})

            def do_POST(self):
                if self.path != '/v1/chat/completions':
                    return self.reply(404, {'error': 'Fake model route not found.'})
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                owner.requests.append(payload)
                content = json.dumps(DECISION) if 'response_format' in payload else REPLY
                return self.reply(200, {
                    'id': 'fixture-completion', 'object': 'chat.completion', 'created': int(time.time()), 'model': MODEL,
                    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': content}, 'finish_reason': 'stop'}],
                    'usage': {'prompt_tokens': 32, 'completion_tokens': 12, 'total_tokens': 44},
                })
        super().__init__(('127.0.0.1', 0), Handler)


def serve(server):
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.02), daemon=True)
    thread.start()
    return thread


def run_worker(python, hermes, port, token, folder, payload):
    # This is a fixture network guard, not a substitute for OpenShell isolation.
    # The real worker may contact only this check's bridge, including during imports.
    (folder / 'sitecustomize.py').write_text('''import sys

def local_only(event, args):
    if event == 'socket.getaddrinfo' and args[0] not in ('127.0.0.1', 'localhost', '::1'):
        raise PermissionError('Compatibility check permits only its local fixture')
    if event == 'socket.connect':
        address = args[1]
        if not isinstance(address, tuple) or address[0] not in ('127.0.0.1', '::1') or address[1] != PORT:
            raise PermissionError('Compatibility check permits only its local bridge')
sys.addaudithook(local_only)
'''.replace('PORT', str(port)))
    env = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL', 'LD_LIBRARY_PATH') if key in os.environ}
    env.update({'HOME': str(folder), 'TMPDIR': str(folder), 'HERMES_HOME': str(folder / 'hermes-home'),
                'DND_HERMES_DIR': str(hermes), 'DND_MODEL_URL': f'http://127.0.0.1:{port}/v1',
                'DND_MODEL_NAME': MODEL, 'DND_MODEL_API_KEY': token, 'HERMES_DISABLE_TELEMETRY': '1',
                'PYTHONPATH': str(folder) + os.pathsep + str(ROOT), 'PYTHONUNBUFFERED': '1',
                'PYTHONDONTWRITEBYTECODE': '1', 'HF_HUB_OFFLINE': '1'})
    started = time.monotonic()
    process = subprocess.Popen([str(python), '-m', 'hermes.scripts.worker'], cwd=ROOT, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, start_new_session=True)
    try:
        stdout, _ = process.communicate(json.dumps(payload), timeout=25)
        result = json.loads(stdout)
        if process.returncode or not isinstance(result, dict):
            raise RuntimeError('Hermes worker did not return a valid response.')
        return result, round(time.monotonic() - started, 3)
    except subprocess.TimeoutExpired:
        raise RuntimeError('Hermes fixture worker exceeded its 25-second deadline.') from None
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=3)
        for pipe in (process.stdin, process.stdout, process.stderr):
            pipe.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hermes-dir', type=Path,
                        default=Path(os.environ.get('DND_HERMES_DIR', '/home/jetson/.hermes/hermes-agent')))
    parser.add_argument('--python', type=Path, help='Installed Hermes interpreter; defaults to HERMES_DIR/venv/bin/python.')
    parser.add_argument('--output', type=Path, default=ROOT / 'runtime/hermes-bridge-check.json')
    args = parser.parse_args(argv)
    python = args.python or Path(os.environ.get('DND_HERMES_PYTHON', str(args.hermes_dir / 'venv/bin/python')))
    if not python.is_file() or not (args.hermes_dir / 'run_agent.py').is_file():
        parser.error('Install the pinned Hermes checkout and interpreter first.')
    model = FakeModel()
    model_thread = serve(model)
    bridge = RecordingBridge(secrets.token_hex(32), model_url=f'http://127.0.0.1:{model.server_port}/v1')
    server = make_server(bridge, port=0)
    bridge_thread = serve(server)
    report = {'model': 'fake local OpenAI model; no inference', 'hardware': 'unused', 'checks': []}
    try:
        with tempfile.TemporaryDirectory(prefix='hermes-bridge-check-') as temporary:
            for task in ('narrate', 'interpret'):
                folder = Path(temporary) / task
                folder.mkdir()
                incoming = len(bridge.received)
                outgoing = len(model.requests)
                payload = {'task': task, 'actor': {'name': 'Adi', 'hero': 'fighter'}, 'stage_index': 0,
                           'status': 'active', 'fallback_text': REPLY, 'roll': {'success': True},
                           'scene': 'A locked gate blocks Blackthorn Keep.', 'message': 'What is happening?',
                           'history': [], 'available_actions': [], 'party': [{'name': 'Adi', 'hero': 'fighter'}]}
                try:
                    result, seconds = run_worker(python, args.hermes_dir, server.server_port,
                                                 bridge._token.decode(), folder, payload)
                    expected = {'text': REPLY} if task == 'narrate' else {'decision': DECISION}
                    passed = result == expected and len(model.requests) > outgoing
                    check = {'task': task, 'passed': passed, 'seconds': seconds, 'result': result}
                except (RuntimeError, ValueError, OSError) as exc:
                    check = {'task': task, 'passed': False, 'error': str(exc)}
                check['incoming_requests'] = bridge.received[incoming:]
                check['proxied_requests'] = model.requests[outgoing:]
                report['checks'].append(check)
        report['passed'] = all(check['passed'] for check in report['checks'])
    finally:
        server.shutdown()
        server.server_close()
        bridge_thread.join(2)
        model.shutdown()
        model.server_close()
        model_thread.join(2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    for check in report['checks']:
        fields = [sorted(body) for body in check['incoming_requests']]
        print(json.dumps({'task': check['task'], 'passed': check['passed'], 'seconds': check.get('seconds'), 'request_fields': fields}))
    print('Report: ' + str(args.output))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
