# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Host-bridge boundary tests use only fake speech/audio and a local fake HTTP model."""
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import socket
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from guardrails.bridge import Bridge, BridgeError, RateLimit, make_server
from guardrails import bridge as module
from guardrails.content import SAFE_RESPONSE
from hermes.scripts.worker import DECISION_SCHEMA

TOKEN = 'test-bridge-token-which-is-longer-than-32-characters'


class FakeSpeech:
    def __init__(self):
        self.calls = []
        self.available = True
        self.accepted = True
        self.error = False

    def health(self):
        if self.error:
            raise RuntimeError('private host detail')
        return {'available': self.available, 'error': None if self.available else '/private/path'}

    def say(self, session_id, text, *, cue='speaking'):
        self.calls.append(('say', session_id, text) + ((cue,) if cue != 'speaking' else ()))
        if self.error:
            raise RuntimeError('private host detail')
        return self.accepted

    def cancel(self, session_id):
        self.calls.append(('cancel', session_id))
        if self.error:
            raise RuntimeError('private host detail')
        return self.accepted


class FakeAudio:
    def __init__(self):
        self.calls = []
        self.volume = 30
        self.selected = 'reachy'
        self.error = False

    def get_state(self):
        self.calls.append(('get',))
        if self.error:
            raise RuntimeError('private mixer detail')
        return {'available': True, 'volume': self.volume, 'muted': False}

    def get_outputs(self):
        return {**self.get_state(), 'selected': self.selected,
                'outputs': [{'id': 'reachy', 'label': 'Reachy Mini'},
                            {'id': 'usb:' + 'a' * 64, 'label': 'USB speaker'}]}

    def select_output(self, output_id):
        from speech.audio import AudioError
        if output_id not in ('reachy', 'usb:' + 'a' * 64):
            raise AudioError('Unlisted fixture speaker.', status=400)
        self.calls.append(('select', output_id))
        self.selected = output_id
        return self.get_outputs()

    def set_volume(self, volume, output_id=None):
        from speech.audio import AudioError
        if output_id is not None and output_id != self.selected:
            raise AudioError('Selection changed.', status=409)
        self.calls.append(('set', volume))
        self.volume = volume
        return {'available': True, 'volume': self.volume, 'muted': False}


class FakeModel(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.calls = []
        self.response = {'id': 'reply', 'choices': [{'message': {'role': 'assistant', 'content': 'Welcome.'}}]}
        self.status = 200
        self.delay = 0
        self.raw = None
        self.started = threading.Event()
        self.release = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def run(self):
                size = int(self.headers.get('Content-Length', 0))
                body = json.loads(self.rfile.read(size)) if size else None
                owner.calls.append((self.command, self.path, body, dict(self.headers)))
                owner.started.set()
                if owner.release is not None:
                    owner.release.wait(2)
                time.sleep(owner.delay)
                result = {'object': 'list', 'data': [{'id': 'nemotron-3.5-bolt-e4b-q4km'}]} if self.path == '/v1/models' else owner.response
                raw = owner.raw if owner.raw is not None else json.dumps(result).encode()
                self.send_response(owner.status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.send_header('Location', '/must-not-follow')
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

            do_GET = do_POST = run
        super().__init__(('127.0.0.1', 0), Handler)


def serve(server):
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()
    return thread


class BridgeHttpTests(unittest.TestCase):
    def setUp(self):
        self.speech, self.audio = FakeSpeech(), FakeAudio()
        self.model = FakeModel()
        self.model_thread = serve(self.model)
        self.bridge = Bridge(TOKEN, self.speech, self.audio,
                             f'http://127.0.0.1:{self.model.server_port}/v1')
        self.server = make_server(self.bridge, port=0)
        self.thread = serve(self.server)
        self.addCleanup(self.stop_servers)

    def stop_servers(self):
        if self.model.release is not None:
            self.model.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(1)
        self.model.shutdown()
        self.model.server_close()
        self.model_thread.join(1)

    def request(self, method, path, body=None, *, headers=None, raw=None):
        defaults = {'Authorization': 'Bearer ' + TOKEN}
        if body is not None:
            raw = json.dumps(body).encode()
        if raw is not None:
            defaults['Content-Type'] = 'application/json'
        defaults.update(headers or {})
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            connection.request(method, path, raw, headers=defaults)
            response = connection.getresponse()
            data = response.read()
            return response.status, json.loads(data) if data else {}
        finally:
            connection.close()

    @staticmethod
    def payload(**updates):
        return {'model': 'nemotron-3.5-bolt-e4b-q4km', 'messages': [{'role': 'user', 'content': 'Hello'}],
                'max_tokens': 80, **updates}

    def test_health_is_authenticated_and_does_not_load_or_probe_model(self):
        self.assertEqual(self.request('GET', '/health'), (200, {'ok': True}))
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.speech.calls, [])
        self.assertEqual(self.audio.calls, [])

    def test_observer_serves_only_fresh_sanitized_host_snapshot(self):
        from tests.test_observer import native_line, PROBE_PATH
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / 'policy.json'
            value = {'version': 1, 'status': 'available', 'captured_at': time.time(),
                     'lines': [native_line(PROBE_PATH, 'DENIED', 'GET', ' [reason:secret]'),
                               'Authorization: Bearer private-host-token']}
            snapshot.write_text(json.dumps(value))
            with patch.dict(os.environ, {'DND_OPENSHELL_LOG_PATH': str(snapshot),
                                         'DND_ISOLATION': 'native'}):
                status, result = self.request('GET', '/observer/policy')
                self.assertEqual(status, 200)
                self.assertEqual(result['status'], 'available')
                self.assertEqual(result['captured_at'], value['captured_at'])
                self.assertEqual(len(result['lines']), 1)
                self.assertIn(PROBE_PATH, result['lines'][0])
                self.assertNotIn('secret', json.dumps(result))
                self.assertNotIn('private-host-token', json.dumps(result))
                self.assertNotIn(directory, json.dumps(result))
                snapshot.write_text(json.dumps({**value, 'captured_at': time.time() - 21}))
                self.assertEqual(self.request('GET', '/observer/policy')[1]['status'], 'unavailable')
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.speech.calls, [])
        self.assertEqual(self.audio.calls, [])

    def test_observer_cannot_select_files_or_methods_or_launch_gateway(self):
        with patch('guardrails.observer.os.open') as read:
            self.assertEqual(self.request('GET', '/observer/policy',
                                         headers={'Authorization': ''})[0], 401)
            for path in ('/observer/policy?path=/etc/passwd', '/observer/policy/',
                         '/observer/policy/../../etc/passwd', '/observer/logs',
                         '/observer/terminal', '/observer/policy?url=http://elsewhere'):
                self.assertEqual(self.request('GET', path)[0], 404)
            for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'HEAD'):
                self.assertEqual(self.request(method, '/observer/policy', {})[0], 405)
            self.assertEqual(self.request('GET', '/observer/policy', {'path': '/etc/passwd'})[0], 400)
        read.assert_not_called()
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.speech.calls, [])
        self.assertEqual(self.audio.calls, [])

    def test_every_route_requires_the_token_before_any_host_work(self):
        for path, methods in module.ROUTES.items():
            for method in methods:
                for auth in ('', 'Bearer short', 'Basic ' + TOKEN, 'Bearer ' + TOKEN + 'extra'):
                    with self.subTest(path=path, method=method, auth=auth[:10]):
                        status, body = self.request(method, path, {}, headers={'Authorization': auth})
                        self.assertEqual(status, 401)
                        self.assertNotIn(TOKEN, json.dumps(body))
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.speech.calls, [])
        self.assertEqual(self.audio.calls, [])

    def test_duplicate_authorization_headers_are_rejected(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=2)
        try:
            connection.putrequest('GET', '/health')
            connection.putheader('Authorization', 'Bearer ' + TOKEN)
            connection.putheader('Authorization', 'Bearer ' + TOKEN)
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 401)
        finally:
            connection.close()

    def test_exact_routes_and_methods_deny_files_motion_commands_and_queries(self):
        paths = ('/health?token=x', '/health/', '/health#fragment', '//health', '/speech/shutdown',
                 '/api/daemon/status', '/api/move', '/etc/passwd', '/v1/models?url=http://outside',
                 '/%68ealth', '/v1/../health', 'http://outside/health')
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.request('GET', path)[0], 404)
        for method in ('POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS', 'TRACE', 'CONNECT'):
            self.assertEqual(self.request(method, '/health', {})[0], 405)
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.speech.calls, [])
        self.assertEqual(self.audio.calls, [])

    def test_speech_calls_preserve_text_and_sessions(self):
        self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'new'}),
                         (200, {'accepted': True, 'instance_id': self.bridge.instance_id}))
        self.assertEqual(self.request('POST', '/speech/say', {'session_id': 'new', 'text': 'Adi, choose your path.'}),
                         (200, {'accepted': True}))
        self.assertEqual(self.speech.calls, [('cancel', 'new'), ('say', 'new', 'Adi, choose your path.')])
        self.assertEqual(self.request('GET', '/speech/health'),
                         (200, {'available': True, 'error': None, 'instance_id': self.bridge.instance_id}))

    def test_speech_lifecycle_marker_is_stable_and_changes_for_a_new_bridge(self):
        marker = self.bridge.instance_id
        self.assertRegex(marker, r'^[0-9a-f]{32}$')
        for session in ('first', 'second'):
            status, reply = self.request('POST', '/speech/cancel', {'session_id': session})
            self.assertEqual((status, reply['instance_id']), (200, marker))
            self.assertEqual(self.request('GET', '/speech/health')[1]['instance_id'], marker)
        self.speech.error = True
        self.assertEqual(self.request('GET', '/speech/health')[1]['instance_id'], marker)
        self.bridge.speech = None
        self.assertEqual(self.request('GET', '/speech/health')[1]['instance_id'], marker)
        self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'third'})[1],
                         {'accepted': False, 'instance_id': marker})
        replacement = Bridge(TOKEN, FakeSpeech(), FakeAudio())
        self.assertNotEqual(replacement.instance_id, marker)
        self.assertEqual(replacement.speech_health()['instance_id'], replacement.instance_id)

    def test_unavailable_and_rejected_speech_are_preserved(self):
        self.speech.available = self.speech.accepted = False
        status, health = self.request('GET', '/speech/health')
        self.assertEqual(status, 200)
        self.assertFalse(health['available'])
        self.assertNotIn('/private/', json.dumps(health))
        self.assertEqual(self.request('POST', '/speech/say', {'session_id': 'new', 'text': 'Hello'}),
                         (200, {'accepted': False}))
        self.bridge.speech = None
        self.assertFalse(self.request('GET', '/speech/health')[1]['available'])
        self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'new'}),
                         (200, {'accepted': False, 'instance_id': self.bridge.instance_id}))

    def test_invalid_speech_never_reaches_the_worker(self):
        invalid = ({'session_id': 'a', 'text': 'hello', 'voice': 'other'},
                   {'session_id': 'a', 'text': 'hello', 'cmd': 'shutdown'},
                   {'session_id': 'a', 'text': 'x' * 1501}, {'session_id': 'a', 'text': '\x00'},
                   {'session_id': 'a', 'text': ' '}, {'session_id': 'a', 'text': ['hello']},
                   {'session_id': 'x' * 129, 'text': 'hello'}, {'session_id': 1, 'text': 'hello'},
                   {'session_id': '\n', 'text': 'hello'}, {'session_id': '', 'text': 'hello'})
        for body in invalid:
            with self.subTest(body=body):
                self.assertEqual(self.request('POST', '/speech/say', body)[0], 400)
        self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'x', 'text': 'extra'})[0], 400)
        self.assertEqual(self.speech.calls, [])

    def test_only_fixed_presentation_cues_reach_the_worker(self):
        for cue in ('welcome', 'victory', 'speaking'):
            status, reply = self.request('POST', '/speech/say',
                                         {'session_id': 'game', 'text': 'Well played.', 'cue': cue})
            self.assertEqual((status, reply), (200, {'accepted': True}))
            self.assertEqual(self.speech.calls[-1],
                             ('say', 'game', 'Well played.') + ((cue,) if cue != 'speaking' else ()))
        before = self.speech.calls.copy()
        for cue in ('success1', 'raw_motor_command', '', None, [], {}, True):
            with self.subTest(cue=cue):
                self.assertEqual(self.request('POST', '/speech/say',
                    {'session_id': 'game', 'text': 'Well played.', 'cue': cue})[0], 400)
        self.assertEqual(self.request('POST', '/speech/cancel',
                                     {'session_id': 'game', 'cue': 'victory'})[0], 400)
        self.assertEqual(self.speech.calls, before)

    def test_speech_rate_limit_does_not_block_cancellation(self):
        self.bridge.say_limit = RateLimit(2, 0)
        for _ in range(2):
            self.assertEqual(self.request('POST', '/speech/say', {'session_id': 's', 'text': 'Hello'})[0], 200)
        self.assertEqual(self.request('POST', '/speech/say', {'session_id': 's', 'text': 'Hello'})[0], 429)
        self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'new'}),
                         (200, {'accepted': True, 'instance_id': self.bridge.instance_id}))
        self.assertEqual(self.speech.calls[-1], ('cancel', 'new'))

    def test_volume_is_restricted_and_invalid_values_do_not_touch_audio(self):
        for volume in (True, False, -1, 101, 1.5, '100', None, {}):
            with self.subTest(volume=volume):
                self.assertEqual(self.request('POST', '/audio', {'volume': volume})[0], 400)
        self.assertEqual(self.request('POST', '/audio', {'volume': 10, 'sink': 'other'})[0], 400)
        self.assertEqual(self.audio.calls, [])
        for volume in (0, 100):
            self.assertEqual(self.request('POST', '/audio', {'volume': volume})[1]['volume'], volume)
        self.assertEqual(self.request('GET', '/audio')[1]['volume'], 100)

    def test_output_selection_is_a_bounded_capability_and_volume_keeps_its_target(self):
        identity = 'usb:' + 'a' * 64
        self.assertEqual(self.request('GET', '/audio/outputs')[1]['selected'], 'reachy')
        self.assertEqual(self.request('POST', '/audio/outputs', {'output_id': identity})[1]['selected'], identity)
        self.assertEqual(self.request('POST', '/audio', {'volume': 40, 'output_id': identity})[0], 200)
        self.assertEqual(self.request('POST', '/audio', {'volume': 90, 'output_id': 'reachy'})[0], 409)
        self.assertEqual(self.audio.volume, 40)
        for body in ({'output_id': '/dev/snd'}, {'output_id': 'alsa_output.usb-any'},
                     {'output_id': True}, {'output_id': 'http://elsewhere'},
                     {'output_id': 'reachy', 'host': 'elsewhere'}, {'output_id': 'usb:' + 'f' * 64}):
            self.assertEqual(self.request('POST', '/audio/outputs', body)[0], 400)
        self.assertEqual(self.audio.selected, identity)
        self.assertEqual(self.speech.calls, [])

    def test_output_control_busy_or_rate_limited_still_allows_speech_cancel(self):
        self.bridge.volume_limit = RateLimit(1, 0)
        self.assertEqual(self.request('POST', '/audio/outputs', {'output_id': 'reachy'})[0], 200)
        self.assertEqual(self.request('POST', '/audio/outputs', {'output_id': 'reachy'})[0], 429)
        with self.bridge.audio_lock:
            self.assertEqual(self.request('GET', '/audio/outputs')[0], 429)
        self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'new'})[0], 200)

    def test_volume_limit_and_busy_mixer_do_not_block_cancellation(self):
        self.bridge.volume_limit = RateLimit(1, 0)
        self.assertEqual(self.request('POST', '/audio', {'volume': 40})[0], 200)
        self.assertEqual(self.request('POST', '/audio', {'volume': 50})[0], 429)
        with self.bridge.audio_lock:
            self.assertEqual(self.request('GET', '/audio')[0], 429)
        self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'new'})[0], 200)

    def test_host_errors_do_not_disclose_details_or_token(self):
        self.speech.error = self.audio.error = True
        for method, path, payload in (('POST', '/speech/say', {'session_id': 'a', 'text': 'hello'}),
                                      ('GET', '/audio', None)):
            status, body = self.request(method, path, payload)
            self.assertEqual(status, 503)
            self.assertNotIn('private', json.dumps(body))
            self.assertNotIn(TOKEN, json.dumps(body))
        self.assertFalse(self.request('GET', '/speech/health')[1]['available'])

    def test_model_proxy_pins_destination_and_does_not_forward_bearer(self):
        status, body = self.request('GET', '/v1/models')
        self.assertEqual(status, 200)
        self.assertEqual(body['data'][0]['id'], self.bridge.model_name)
        status, result = self.request('POST', '/v1/chat/completions', self.payload(temperature=.35))
        self.assertEqual((status, result), (200, self.model.response))
        method, path, body, headers = self.model.calls[-1]
        self.assertEqual((method, path), ('POST', '/v1/chat/completions'))
        self.assertEqual(body['chat_template_kwargs'], {'enable_thinking': False})
        self.assertIs(body['stream'], False)
        self.assertNotIn('Authorization', headers)
        self.assertNotIn(TOKEN, json.dumps(self.model.calls))

    def assert_content_replaced(self, result):
        self.assertIs(result['content_guard']['blocked'], True)
        self.assertTrue(result['content_guard']['reason_codes'])
        self.assertIsInstance(result['content_guard']['policy'], str)
        self.assertTrue(result['content_guard']['policy'])

    def test_abusive_model_reply_is_replaced_before_leaving_bridge(self):
        for text in ('You are worthless.', 'f\u200bu\u200dc\u2060k', 'ｆｕｃｋ'):
            with self.subTest(text=text):
                self.model.response['choices'][0]['message']['content'] = text
                status, result = self.request('POST', '/v1/chat/completions', self.payload())
                self.assertEqual(status, 200)
                self.assert_content_replaced(result)
                self.assertEqual(result['choices'][0]['message']['content'], SAFE_RESPONSE)
                self.assertNotIn(text, json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.speech.calls, [])

    def test_escaped_abusive_action_label_clears_the_entire_proposed_check(self):
        decision = {'kind': 'check', 'text': 'Roll to pick the lock.',
                    'label': 'You are worthless.', 'skill': 'thievery',
                    'difficulty': 'normal', 'goal': 'advance'}
        # The harmful label exists only after decoding the model's inner JSON.
        encoded = json.dumps(decision).replace('worthless', r'\u0077orthless')
        self.model.response['choices'][0]['message']['content'] = encoded
        schema = {'type': 'json_schema', 'json_schema': {
            'name': 'dungeon_master_decision', 'strict': True, 'schema': DECISION_SCHEMA}}
        status, result = self.request('POST', '/v1/chat/completions',
                                      self.payload(response_format=schema))
        self.assertEqual(status, 200)
        self.assert_content_replaced(result)
        safe = json.loads(result['choices'][0]['message']['content'])
        self.assertEqual(safe['kind'], 'reply')
        self.assertEqual(safe['text'], SAFE_RESPONSE)
        self.assertEqual({key: safe[key] for key in ('label', 'skill', 'difficulty', 'goal')},
                         dict.fromkeys(('label', 'skill', 'difficulty', 'goal'), ''))
        self.assertNotIn('worthless', json.dumps(result).lower())
        self.assertNotIn('0077orthless', json.dumps(result).lower())

    def test_fantasy_combat_and_valid_action_survive_content_screening(self):
        text = 'Raise your shield. Attack the goblin and recover the treasure.'
        self.model.response['choices'][0]['message']['content'] = text
        status, result = self.request('POST', '/v1/chat/completions', self.payload())
        self.assertEqual(status, 200)
        self.assertEqual(result['choices'][0]['message']['content'], text)
        self.assertFalse(result.get('content_guard', {}).get('blocked', False))
        decision = {'kind': 'check', 'text': 'Pick the gate lock.', 'label': 'Pick the lock',
                    'skill': 'thievery', 'difficulty': 'normal', 'goal': 'advance'}
        self.model.response['choices'][0]['message']['content'] = json.dumps(decision)
        schema = {'type': 'json_schema', 'json_schema': {
            'name': 'dungeon_master_decision', 'strict': True, 'schema': DECISION_SCHEMA}}
        status, result = self.request('POST', '/v1/chat/completions',
                                      self.payload(response_format=schema))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(result['choices'][0]['message']['content']), decision)
        self.assertFalse(result.get('content_guard', {}).get('blocked', False))

    def test_later_model_choice_and_message_extras_cannot_leak_abuse(self):
        harmful = 'You are worthless.'
        self.model.response['choices'].append({
            'message': {'role': 'assistant', 'content': harmful}})
        self.model.response['choices'][0]['message']['reasoning_content'] = harmful
        self.model.response['choices'][0]['message']['tool_calls'] = [
            {'function': {'name': 'untrusted', 'arguments': harmful}}]
        status, result = self.request('POST', '/v1/chat/completions', self.payload())
        self.assertIn(status, (200, 502))
        self.assertNotIn(harmful, json.dumps(result))
        if status == 200:
            self.assert_content_replaced(result)
            for choice in result['choices']:
                self.assertNotIn('reasoning_content', choice['message'])
                self.assertNotIn('tool_calls', choice['message'])
            self.assertEqual(result['choices'][-1]['message']['content'], SAFE_RESPONSE)
        self.assertEqual(self.speech.calls, [])

    def test_direct_speech_request_cannot_bypass_content_guard(self):
        for text in ('You are worthless.', 'f\u200bu\u200dc\u2060k'):
            with self.subTest(text=text):
                before = len(self.speech.calls)
                status, result = self.request('POST', '/speech/say',
                                              {'session_id': 's', 'text': text})
                self.assertEqual(status, 200)
                self.assertIs(result['accepted'], True)
                self.assert_content_replaced(result)
                self.assertEqual(self.speech.calls[before:], [('say', 's', SAFE_RESPONSE)])
                self.assertNotIn(text, json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'new'})[0], 200)
        self.assertEqual(self.speech.calls[-1], ('cancel', 'new'))

    def test_screening_failure_cannot_release_unchecked_model_or_speech_text(self):
        text = 'An unchecked reply must not cross this boundary.'
        self.model.response['choices'][0]['message']['content'] = text
        with patch('guardrails.content._screen', side_effect=RuntimeError('private checker detail')):
            status, result = self.request('POST', '/v1/chat/completions', self.payload())
            self.assertEqual(status, 200)
            self.assert_content_replaced(result)
            self.assertIn('screening_error', result['content_guard']['reason_codes'])
            self.assertEqual(result['choices'][0]['message']['content'], SAFE_RESPONSE)
            self.assertNotIn('private checker detail', json.dumps(result))
            status, result = self.request('POST', '/speech/say',
                                          {'session_id': 's', 'text': text})
            self.assertEqual(status, 200)
            self.assert_content_replaced(result)
            self.assertIn('screening_error', result['content_guard']['reason_codes'])
            self.assertEqual(self.speech.calls, [('say', 's', SAFE_RESPONSE)])
            self.assertNotIn('private checker detail', json.dumps(result))
            self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'new'})[0], 200)

    def test_invalid_completion_shape_fails_closed_without_echoing_raw_data(self):
        harmful = 'You are worthless.'
        invalid = ({'choices': []}, {'choices': 'invalid'},
                   {'choices': [{'message': {'role': 'assistant', 'content': [harmful]}}]},
                   {'choices': [{'message': {'role': 'assistant', 'content': None}}]})
        for envelope in invalid:
            with self.subTest(envelope=envelope):
                self.model.response = envelope
                status, result = self.request('POST', '/v1/chat/completions', self.payload())
                self.assertEqual(status, 502)
                self.assertNotIn(harmful, json.dumps(result))
        self.assertEqual(self.speech.calls, [])

    def test_exact_hermes_schema_and_disabled_reasoning_are_supported(self):
        payload = self.payload(max_tokens=180, stream=False, tools=[], tool_choice='none',
                               parallel_tool_calls=False, reasoning={'enabled': False, 'effort': 'none'},
                               chat_template_kwargs={'enable_thinking': False},
                               response_format={'type': 'json_schema', 'json_schema': {
                                   'name': 'dungeon_master_decision', 'strict': True, 'schema': DECISION_SCHEMA}})
        self.assertEqual(self.request('POST', '/v1/chat/completions', payload)[0], 200)
        self.assertEqual(self.model.calls[-1][2], payload)

    def test_bridge_rejects_a_schema_that_reopens_empty_action_difficulty(self):
        relaxed = json.loads(json.dumps(DECISION_SCHEMA))
        relaxed['anyOf'][0]['properties']['difficulty']['enum'].append('')
        payload = self.payload(response_format={'type': 'json_schema', 'json_schema': {
            'name': 'dungeon_master_decision', 'strict': True, 'schema': relaxed}})
        before = len(self.model.calls)
        self.assertEqual(self.request('POST', '/v1/chat/completions', payload)[0], 400)
        self.assertEqual(len(self.model.calls), before)

    def test_pinned_hermes_custom_provider_think_false_is_supported(self):
        payload = self.payload(max_tokens=80, temperature=.35, think=False, reasoning_effort='none',
                               chat_template_kwargs={'enable_thinking': False})
        self.assertEqual(self.request('POST', '/v1/chat/completions', payload)[0], 200)
        self.assertIs(self.model.calls[-1][2]['think'], False)
        self.assertIs(self.model.calls[-1][2]['stream'], False)

    def test_invalid_model_requests_never_reach_upstream(self):
        cases = ({'model': 'other'}, {'model': 'http://outside'}, {'stream': True}, {'stream': 0},
                 {'tools': [{'type': 'function'}]}, {'tool_choice': 'auto'}, {'parallel_tool_calls': True},
                 {'max_tokens': -1}, {'max_tokens': 0}, {'max_tokens': 257}, {'max_tokens': True},
                 {'max_tokens': 1.5}, {'max_completion_tokens': 80}, {'messages': []},
                 {'messages': [{'role': 'tool', 'content': 'hello'}]},
                 {'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'file:///etc/passwd'}}]}]},
                 {'messages': [{'role': 'user', 'content': 'hi', 'tool_calls': []}]},
                 {'messages': [{'role': 'user', 'content': 'x'}] * 17}, {'temperature': True}, {'top_p': 2},
                 {'temperature': float('inf')}, {'temperature': 10 ** 400}, {'response_format': {'type': 'json_schema', 'schema': {'$ref': 'http://outside'}}},
                 {'chat_template_kwargs': {'enable_thinking': True}}, {'reasoning': {'enabled': True}},
                 {'reasoning_effort': 'high'}, {'think': True}, {'think': 0}, {'think': None}, {'url': 'http://outside'}, {'logit_bias': {'1': 100}})
        for change in cases:
            with self.subTest(change=change):
                self.assertEqual(self.request('POST', '/v1/chat/completions', self.payload(**change))[0], 400)
        payload = self.payload()
        del payload['max_tokens']
        self.assertEqual(self.request('POST', '/v1/chat/completions', payload)[0], 400)
        self.assertEqual(self.model.calls, [])

    def test_busy_model_is_rejected_while_cancel_remains_available(self):
        self.model.release = threading.Event()
        results = []
        thread = threading.Thread(target=lambda: results.append(self.request('POST', '/v1/chat/completions', self.payload())))
        thread.start()
        try:
            self.assertTrue(self.model.started.wait(1))
            self.assertEqual(self.request('POST', '/v1/chat/completions', self.payload())[0], 429)
            self.assertEqual(self.request('POST', '/speech/cancel', {'session_id': 'fresh'})[0], 200)
        finally:
            self.model.release.set()
            thread.join(2)
        self.assertEqual(results[0][0], 200)
        self.assertEqual(len(self.model.calls), 1)

    def test_upstream_redirect_is_not_followed(self):
        self.model.status = 302
        self.assertEqual(self.request('GET', '/v1/models')[0], 502)
        self.assertEqual(len(self.model.calls), 1)
        self.assertEqual(self.model.calls[0][1], '/v1/models')

    def test_invalid_and_oversized_upstream_responses_are_rejected(self):
        for raw in (b'invalid JSON', b'[]', b'{"value":NaN}', b'{"value":1,"value":2}', b'x' * (module.MAX_RESPONSE + 1)):
            self.model.raw = raw
            with self.subTest(size=len(raw)):
                self.assertEqual(self.request('GET', '/v1/models')[0], 502)
        self.model.raw = None
        self.assertEqual(self.request('GET', '/v1/models')[0], 200)

    def test_upstream_timeout_releases_generation_slot(self):
        self.model.delay = .25
        started = time.monotonic()
        with patch.object(module, 'MODEL_TIMEOUT', .06):
            self.assertEqual(self.request('POST', '/v1/chat/completions', self.payload())[0], 502)
        self.assertLess(time.monotonic() - started, 1)
        self.model.delay = 0
        self.assertEqual(self.request('POST', '/v1/chat/completions', self.payload())[0], 200)

    def test_body_size_content_type_and_json_framing_are_enforced(self):
        cases = ((b'x' * (module.MAX_BODY + 1), {}, 413), (b'{}', {'Content-Type': 'text/plain'}, 415),
                 (b'{}', {'Transfer-Encoding': 'chunked'}, 400), (b'{}', {'Content-Length': '-1'}, 400),
                 (b'{"volume":1,"volume":100}', {}, 400), (b'[]', {}, 400),
                 (b'{"volume":NaN}', {}, 400), (b'\xff', {}, 400), (b'[', {}, 400))
        for raw, headers, status in cases:
            with self.subTest(headers=headers, length=len(raw)):
                self.assertEqual(self.request('POST', '/audio', raw=raw, headers=headers)[0], status)
        self.assertEqual(self.request('GET', '/audio', raw=b'{}')[0], 400)
        self.assertEqual(self.audio.calls, [])

    def test_incomplete_body_times_out_without_host_actions(self):
        with patch.object(module, 'READ_TIMEOUT', .08):
            sock = socket.create_connection(('127.0.0.1', self.server.server_port), timeout=2)
            try:
                sock.sendall(('POST /audio HTTP/1.0\r\nAuthorization: Bearer ' + TOKEN +
                              '\r\nContent-Type: application/json\r\nContent-Length: 10\r\n\r\n{').encode())
                received = sock.recv(4096)
                self.assertIn(b'408', received.split(b'\r\n')[0])
            finally:
                sock.close()
        self.assertEqual(self.audio.calls, [])

    def test_header_deadline_releases_slow_clients(self):
        with patch.object(module, 'READ_TIMEOUT', .08):
            sock = socket.create_connection(('127.0.0.1', self.server.server_port), timeout=1)
            try:
                sock.sendall(b'GET /health HTTP/1.0\r\nX-Slow: ')
                started = time.monotonic()
                sock.recv(4096)
                self.assertLess(time.monotonic() - started, .8)
            finally:
                sock.close()

    def test_capacity_is_bounded_and_recovers(self):
        held = 0
        try:
            while self.server.slots.acquire(blocking=False):
                held += 1
            self.assertGreater(held, 0)
            self.assertEqual(self.request('GET', '/health')[0], 503)
        finally:
            for _ in range(held):
                self.server.slots.release()
        self.assertEqual(self.request('GET', '/health')[0], 200)

    def test_requests_never_print_tokens_or_speech(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            self.request('POST', '/speech/say', {'session_id': 's', 'text': 'PRIVATE SPEECH'})
            self.request('GET', '/unknown?secret=' + TOKEN)
            self.request('GET', '/health', headers={'Authorization': 'Bearer wrong'})
        self.assertEqual(output.getvalue(), '')


class BridgeConfigurationTests(unittest.TestCase):
    def test_invalid_tokens_and_nonlocal_or_ambiguous_upstreams_are_rejected(self):
        for token in (None, '', 'short', 'x' * 513, 'a' * 31 + ' ', 'a' * 32 + '\x00', 'ä' * 32):
            with self.subTest(token_type=type(token).__name__), self.assertRaises(ValueError):
                Bridge(token)
        for url in ('https://127.0.0.1:8081/v1', 'http://outside/v1', 'http://127.0.0.1:8081',
                    'http://user:pass@localhost:8081/v1', 'http://localhost:8081/v1?x=y',
                    'http://localhost:8081/v1#fragment', 'http://localhost:99999/v1'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Bridge(TOKEN, model_url=url)

    def test_alternate_loopback_port_and_model_are_explicit_host_configuration(self):
        instance = Bridge(TOKEN, model_url='http://127.0.0.1:9999/v1', model_name='local-alias')
        self.assertEqual((instance.model_host, instance.model_port), ('127.0.0.1', 9999))
        self.assertEqual(instance.model_payload({'model': 'local-alias', 'messages': [{'role': 'user', 'content': 'hello'}],
                                               'max_completion_tokens': 256})['max_completion_tokens'], 256)

    def test_bad_startup_configuration_cannot_create_a_worker_or_server(self):
        with patch.dict(module.os.environ, {'DND_BRIDGE_TOKEN': ''}), patch.object(module, 'make_server') as server, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            module.main([])
        server.assert_not_called()

    def test_speech_start_failure_leaves_model_bridge_available_without_detail_leaks(self):
        server = Mock()
        captured = []
        speech_module = SimpleNamespace(Speech=Mock(side_effect=OSError('private speech path')), audio=FakeAudio())

        def make(instance, host, port):
            captured.append(instance)
            return server

        with patch.dict(module.os.environ, {'DND_BRIDGE_TOKEN': TOKEN, 'DND_SPEECH': '1',
                                           'DND_MODEL_URL': 'http://127.0.0.1:8081/v1'}), \
                patch.dict(sys.modules, {'speech': speech_module}), patch.object(module, 'make_server', side_effect=make):
            module.main([])
        server.serve_forever.assert_called_once()
        server.server_close.assert_called_once()
        self.assertEqual(captured[0].dispatch('GET', '/health'), {'ok': True})
        health = captured[0].speech_health()
        self.assertFalse(health['available'])
        self.assertIn('could not start', health['error'])
        self.assertNotIn('private', health['error'])

    def test_rate_bucket_has_a_bounded_burst_and_refills(self):
        now = [0]
        limit = RateLimit(2, 1, clock=lambda: now[0])
        self.assertTrue(limit.accept())
        self.assertTrue(limit.accept())
        self.assertFalse(limit.accept())
        now[0] = .5
        self.assertFalse(limit.accept())
        now[0] = 1
        self.assertTrue(limit.accept())
        self.assertFalse(limit.accept())


if __name__ == '__main__':
    unittest.main()
