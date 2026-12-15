# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Inert host capabilities for OpenShell tests: no model, SDK, audio, or motors."""
import argparse
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from guardrails.bridge import Bridge, make_server


class FixtureSpeech:
    def __init__(self):
        self.session = None

    def health(self):
        return {'available': True}

    def cancel(self, session_id):
        self.session = session_id
        return True

    def say(self, session_id, text, *, cue='speaking'):
        return self.session == session_id


class FixtureAudio:
    def __init__(self):
        self.volume = 0
        self.selected = 'reachy'

    def get_state(self):
        return {'available': True, 'volume': self.volume, 'muted': False}

    def get_outputs(self):
        return {**self.get_state(), 'selected': self.selected,
                'outputs': [{'id': 'reachy', 'label': 'Reachy Mini'},
                            {'id': 'usb:' + 'a' * 64, 'label': 'Fixture USB speaker'}]}

    def select_output(self, output_id):
        from speech.audio import AudioError
        if output_id not in ('reachy', 'usb:' + 'a' * 64):
            raise AudioError('Unknown fixture output.', status=400)
        self.selected = output_id
        return self.get_outputs()

    def set_volume(self, value, output_id=None):
        from speech.audio import AudioError
        if output_id is not None and output_id != self.selected:
            raise AudioError('Selection changed.', status=409)
        self.volume = value
        return self.get_state()


class FixtureBridge(Bridge):
    def dispatch(self, method, path, body=None):
        if path == '/health':
            return {'ok': True, 'test_fixture': True}
        return super().dispatch(method, path, body)


class ModelHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({'data': [{'id': 'nemotron-3.5-bolt-e4b-q4km'}]}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    args = parser.parse_args()
    model = ThreadingHTTPServer(('127.0.0.1', 0), ModelHandler)
    bridge = FixtureBridge(os.environ['DND_BRIDGE_TOKEN'], FixtureSpeech(), FixtureAudio(),
                          model_url=f'http://127.0.0.1:{model.server_port}/v1')
    server = make_server(bridge, args.host)
    thread = threading.Thread(target=model.serve_forever, daemon=True)
    thread.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        model.shutdown()
        model.server_close()
        thread.join(timeout=2)


if __name__ == '__main__':
    main()
