#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Authenticated host bridge; model, speech and hardware stay outside the sandbox.

Importing this module does not import a robot SDK, start a worker, or load a model.
Only main() creates the existing Speech worker. Never publish this port as the UI.
"""
from __future__ import annotations

import argparse
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
import re
import signal
import socket
import threading
import time
import uuid
from urllib.parse import urlsplit

from guardrails.content import guard_text
from guardrails.output import evidence, moderate_completion

MAX_BODY = 32768
MAX_RESPONSE = 65536
READ_TIMEOUT = 5.0
MODEL_TIMEOUT = 18.0
MAX_HANDLERS = 16
MAX_TOKENS = 256
ROUTES = {
    '/health': {'GET'}, '/speech/health': {'GET'},
    '/speech/say': {'POST'}, '/speech/cancel': {'POST'},
    '/audio': {'GET', 'POST'}, '/audio/outputs': {'GET', 'POST'}, '/v1/models': {'GET'},
    '/v1/chat/completions': {'POST'}, '/observer/policy': {'GET'},
}


class BridgeError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def _json(raw):
    def invalid_constant(value):
        raise ValueError('Nonfinite JSON number')
    return json.loads(raw, object_pairs_hook=_object, parse_constant=invalid_constant)


def _fields(body, required, optional=()):
    if not isinstance(body, dict) or not set(required) <= body.keys() or body.keys() - set(required) - set(optional):
        raise BridgeError(400, 'Send exactly the documented fields for this operation.')


def _session(body):
    value = body['session_id']
    if not isinstance(value, str) or not value.strip() or len(value) > 128 or any(ord(c) < 32 for c in value):
        raise BridgeError(400, 'session_id must be a nonempty string of at most 128 characters.')
    return value


class RateLimit:
    """Small token bucket. Cancellation never uses the mutation rate limits."""
    def __init__(self, burst, per_second, clock=time.monotonic):
        self.burst, self.per_second, self.clock = burst, per_second, clock
        self.tokens, self.updated = float(burst), clock()
        self.lock = threading.Lock()

    def accept(self):
        with self.lock:
            now = self.clock()
            self.tokens = min(self.burst, self.tokens + max(0, now - self.updated) * self.per_second)
            self.updated = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True


class Bridge:
    def __init__(self, token, speech=None, audio=None,
                 model_url='http://127.0.0.1:8081/v1', model_name='nemotron-3.5-bolt-e4b-q4km'):
        if not isinstance(token, str) or len(token) < 32 or len(token) > 512 or not token.isascii() or any(not 33 <= ord(c) <= 126 for c in token):
            raise ValueError('DND_BRIDGE_TOKEN must contain 32–512 ASCII characters without whitespace.')
        parsed = urlsplit(model_url)
        try:
            valid = (parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', '::1', 'localhost')
                     and parsed.path == '/v1' and not parsed.username and not parsed.password
                     and not parsed.query and not parsed.fragment and (parsed.port is None or 0 < parsed.port <= 65535))
        except ValueError:
            valid = False
        if not valid:
            raise ValueError('DND_MODEL_URL must be an HTTP loopback URL ending in /v1, without credentials, query or fragment.')
        if not isinstance(model_name, str) or not model_name.strip() or len(model_name) > 128:
            raise ValueError('DND_MODEL_NAME must be a nonempty model alias of at most 128 characters.')
        self._token = token.encode('ascii')
        self.instance_id = uuid.uuid4().hex  # Public lifecycle marker, never an authorization credential.
        self.model_host, self.model_port = parsed.hostname, parsed.port or 80
        self.model_name = model_name
        self.speech, self.audio = speech, audio
        self.speech_error = None
        self.model_lock = threading.Lock()
        self.audio_lock = threading.Lock()
        self.say_limit = RateLimit(8, 2)
        self.volume_limit = RateLimit(10, 5)

    def authenticated(self, headers):
        values = headers.get_all('Authorization', [])
        if len(values) != 1 or not values[0].startswith('Bearer '):
            return False
        try:
            supplied = values[0][7:].encode('ascii')
        except UnicodeEncodeError:
            return False
        return hmac.compare_digest(supplied, self._token)

    def speech_health(self):
        if self.speech is None:
            return {'available': False, 'error': self.speech_error or 'Speech is not enabled on the host bridge.',
                    'instance_id': self.instance_id}
        try:
            state = self.speech.health()
            available = isinstance(state, dict) and state.get('available') is True
            return {'available': available, 'error': None if available else 'Host speech is unavailable.',
                    'instance_id': self.instance_id}
        except Exception:
            return {'available': False, 'error': 'Host speech is unavailable.', 'instance_id': self.instance_id}

    def model_payload(self, body):
        _fields(body, {'model', 'messages'}, {'max_tokens', 'max_completion_tokens', 'temperature', 'top_p',
                'stream', 'tools', 'tool_choice', 'parallel_tool_calls', 'response_format',
                'chat_template_kwargs', 'reasoning', 'reasoning_effort', 'think'})
        if body['model'] != self.model_name:
            raise BridgeError(400, 'Only the configured local model is available.')
        limits = [key for key in ('max_tokens', 'max_completion_tokens') if key in body]
        if len(limits) != 1 or type(body[limits[0]]) is not int or not 1 <= body[limits[0]] <= MAX_TOKENS:
            raise BridgeError(400, f'Specify one integer token limit between 1 and {MAX_TOKENS}.')
        messages = body['messages']
        if not isinstance(messages, list) or not 1 <= len(messages) <= 16:
            raise BridgeError(400, 'Send between 1 and 16 text messages.')
        for message in messages:
            _fields(message, {'role', 'content'})
            if message['role'] not in ('system', 'user', 'assistant') or not isinstance(message['content'], str):
                raise BridgeError(400, 'Only system, user and assistant text messages are allowed.')
        if 'stream' in body and body['stream'] is not False:
            raise BridgeError(400, 'Streaming is disabled on the host bridge.')
        if 'tools' in body and body['tools'] != []:
            raise BridgeError(400, 'Tools are disabled on the host bridge.')
        if 'tool_choice' in body and body['tool_choice'] != 'none':
            raise BridgeError(400, 'Tools are disabled on the host bridge.')
        if 'parallel_tool_calls' in body and body['parallel_tool_calls'] is not False:
            raise BridgeError(400, 'Tools are disabled on the host bridge.')
        for key, upper in (('temperature', 2), ('top_p', 1)):
            if key in body and (type(body[key]) not in (int, float) or not 0 <= body[key] <= upper or not math.isfinite(body[key])):
                raise BridgeError(400, f'{key} is outside the supported range.')
        if 'think' in body and body['think'] is not False:
            raise BridgeError(400, 'Thinking must be disabled.')
        if 'chat_template_kwargs' in body and body['chat_template_kwargs'] != {'enable_thinking': False}:
            raise BridgeError(400, 'Only disabled thinking is supported.')
        if 'reasoning' in body and body['reasoning'] not in ({'enabled': False}, {'enabled': False, 'effort': 'none'}):
            raise BridgeError(400, 'Reasoning must be disabled.')
        if 'reasoning_effort' in body and body['reasoning_effort'] != 'none':
            raise BridgeError(400, 'Reasoning must be disabled.')
        if 'response_format' in body:
            # Permit the game schema, not arbitrary grammars/regexes sent to llama.cpp.
            from hermes.scripts.worker import DECISION_SCHEMA
            expected = {'type': 'json_schema', 'json_schema': {
                'name': 'dungeon_master_decision', 'strict': True, 'schema': DECISION_SCHEMA}}
            if body['response_format'] != expected:
                raise BridgeError(400, 'Only the Dungeon Master decision schema is supported.')
        result = dict(body)
        result['stream'] = False
        result['chat_template_kwargs'] = {'enable_thinking': False}
        return result

    def proxy_model(self, path, body=None):
        generating = body is not None
        if generating and not self.model_lock.acquire(blocking=False):
            raise BridgeError(429, 'The local model is busy. Retry after its current reply.')
        connection = None
        timer = None
        try:
            connection = http.client.HTTPConnection(self.model_host, self.model_port, timeout=2)
            connection.connect()
            upstream_socket = connection.sock

            def expire():
                try:
                    upstream_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            # Covers request, headers and body, including a slowly trickled response.
            timer = threading.Timer(MODEL_TIMEOUT, expire)
            timer.daemon = True
            timer.start()
            upstream_socket.settimeout(MODEL_TIMEOUT)
            raw = json.dumps(body, allow_nan=False).encode() if generating else None
            connection.request('POST' if generating else 'GET', path, body=raw,
                               headers={'Content-Type': 'application/json', 'Accept': 'application/json', 'Connection': 'close'})
            response = connection.getresponse()
            if response.status != 200:
                # Never follow a redirect or relay upstream diagnostics/credentials.
                raise BridgeError(502, 'The local model rejected the bridge request.')
            length = response.getheader('Content-Length')
            if length is not None and (not length.isdecimal() or int(length) > MAX_RESPONSE):
                raise BridgeError(502, 'The local model response exceeded the permitted size.')
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise BridgeError(502, 'The local model response exceeded the permitted size.')
            result = _json(raw)
            if not isinstance(result, dict):
                raise ValueError('Expected model JSON object')
            return moderate_completion(result, structured='response_format' in body) if generating else result
        except BridgeError:
            raise
        except (OSError, ValueError, http.client.HTTPException, RecursionError):
            raise BridgeError(502, 'The local model is unavailable or returned an invalid response.') from None
        finally:
            if timer is not None:
                timer.cancel()
            if connection is not None:
                connection.close()
            if generating:
                self.model_lock.release()

    def dispatch(self, method, path, body=None):
        if path not in ROUTES:
            raise BridgeError(404, 'Not found.')
        if method not in ROUTES[path]:
            raise BridgeError(405, 'Method is not allowed on this bridge route.')
        if path == '/health':
            return {'ok': True}
        if path == '/observer/policy':
            from guardrails.observer import read_host_snapshot
            return read_host_snapshot()
        if path == '/speech/health':
            return self.speech_health()
        if path.startswith('/speech/'):
            _fields(body, {'session_id', 'text'} if path == '/speech/say' else {'session_id'},
                    {'cue'} if path == '/speech/say' else ())
            session = _session(body)
            if path == '/speech/say':
                from speech.cues import valid_cue
                cue = body.get('cue', 'speaking')
                if not valid_cue(cue):
                    raise BridgeError(400, 'Choose speaking, welcome, or victory for the speech cue.')
                text = body['text']
                if not isinstance(text, str) or not text.strip() or len(text) > 1500 or '\x00' in text:
                    raise BridgeError(400, 'Speech text must contain 1–1500 characters without NUL.')
                if not self.say_limit.accept():
                    raise BridgeError(429, 'Speech requests arrived too quickly. Cancellation is still available.')
            checked = guard_text(body['text'], boundary='bridge_speech') if path == '/speech/say' else None
            accepted = False
            if self.speech is not None:
                try:
                    if path == '/speech/say':
                        options = {'cue': cue} if cue != 'speaking' else {}
                        accepted = self.speech.say(session, checked.text, **options)
                    else:
                        accepted = self.speech.cancel(session)
                except Exception:
                    raise BridgeError(503, 'Host speech is unavailable.') from None
            result = {'accepted': accepted is True}
            if checked is not None and checked.blocked:
                result['content_guard'] = evidence(checked)
            if path == '/speech/cancel':
                result['instance_id'] = self.instance_id
            return result
        if path in ('/audio', '/audio/outputs'):
            choosing = path == '/audio/outputs'
            if method == 'POST':
                _fields(body, {'output_id'} if choosing else {'volume'}, () if choosing else {'output_id'})
                if 'output_id' in body and (not isinstance(body['output_id'], str) or
                        not re.fullmatch(r'reachy|usb:[0-9a-f]{64}', body['output_id'])):
                    raise BridgeError(400, 'Choose a host-listed speaker ID.')
                if not choosing and (type(body['volume']) is not int or not 0 <= body['volume'] <= 100):
                    raise BridgeError(400, 'Volume must be an integer between 0 and 100.')
                if not self.volume_limit.accept():
                    raise BridgeError(429, 'Sound requests arrived too quickly.')
            if self.audio is None:
                raise BridgeError(503, 'Speaker control is unavailable.')
            if not self.audio_lock.acquire(blocking=False):
                raise BridgeError(429, 'Speaker control is busy. Retry shortly.')
            try:
                if choosing:
                    return self.audio.get_outputs() if method == 'GET' else self.audio.select_output(body['output_id'])
                if method == 'GET':
                    return self.audio.get_state()
                if 'output_id' in body:
                    return self.audio.set_volume(body['volume'], output_id=body['output_id'])
                return self.audio.set_volume(body['volume'])
            except Exception as exc:
                # Preserve actionable bounded errors, never raw host diagnostics.
                status = getattr(exc, 'status', None)
                if status == 400:
                    raise BridgeError(400, 'Choose a host-listed speaker and a valid volume.') from None
                if status == 409:
                    raise BridgeError(409, 'The speaker changed. Refresh the speaker list.') from None
                raise BridgeError(503, 'The selected speaker is unavailable. Refresh the speaker list.') from None
            finally:
                self.audio_lock.release()
        if path == '/v1/models':
            return self.proxy_model(path)
        if path == '/v1/chat/completions':
            return self.proxy_model(path, self.model_payload(body))
        raise BridgeError(404, 'Not found.')


def make_handler(bridge):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(READ_TIMEOUT)

            def expire_headers():
                try:
                    self.connection.shutdown(socket.SHUT_RD)
                except OSError:
                    pass

            self.header_deadline = threading.Timer(READ_TIMEOUT, expire_headers)
            self.header_deadline.daemon = True
            self.header_deadline.start()

        def finish(self):
            self.header_deadline.cancel()
            super().finish()

        def log_message(self, format, *args):
            pass  # Do not log URLs, headers, tokens, player speech or upstream errors.

        def json_reply(self, status, payload):
            try:
                raw = json.dumps(payload, allow_nan=False).encode()
            except (ValueError, TypeError, RecursionError):
                status, raw = 502, b'{"error":"The host returned an invalid response."}'
            if len(raw) > MAX_RESPONSE:
                status, raw = 502, b'{"error":"The host response exceeded the permitted size."}'
            self.close_connection = True
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            if status == 401:
                self.send_header('WWW-Authenticate', 'Bearer')
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (OSError, TimeoutError):
                pass

        def send_error(self, code, message=None, explain=None):
            self.json_reply(code, {'error': 'Unsupported or malformed HTTP request.'})

        def read_body(self):
            if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                raise BridgeError(400, 'Send one Content-Length without transfer encoding.')
            length = self.headers['Content-Length']
            if not length.isdecimal():
                raise BridgeError(400, 'Content-Length must be a positive integer.')
            size = int(length)
            if not 1 <= size <= MAX_BODY:
                raise BridgeError(413, f'Request body must contain 1–{MAX_BODY} bytes.')
            if self.headers.get_content_type() != 'application/json':
                raise BridgeError(415, 'Send application/json.')
            deadline = time.monotonic() + READ_TIMEOUT
            chunks, remaining = [], size
            while remaining:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError()
                self.connection.settimeout(left)
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    raise BridgeError(400, 'Incomplete JSON body.')
                chunks.append(chunk)
                remaining -= len(chunk)
            self.connection.settimeout(READ_TIMEOUT)
            try:
                return _json(b''.join(chunks))
            except (ValueError, UnicodeError, RecursionError):
                raise BridgeError(400, 'Send a valid JSON object without duplicate fields.') from None

        def handle_operation(self):
            self.header_deadline.cancel()
            try:
                if not bridge.authenticated(self.headers):
                    raise BridgeError(401, 'A valid bridge bearer token is required.')
                # BaseHTTPRequestHandler normalizes //path; reject aliases using
                # the original request target rather than accepting that rewrite.
                target = self.requestline.split()[1]
                if target != self.path or self.path not in ROUTES:
                    raise BridgeError(404, 'Not found. Only exact bridge routes are allowed.')
                if self.command not in ROUTES[self.path]:
                    raise BridgeError(405, 'Method is not allowed on this bridge route.')
                if self.command == 'GET':
                    if self.headers.get('Transfer-Encoding') or self.headers.get_all('Content-Length', []) not in ([], ['0']):
                        raise BridgeError(400, 'GET requests must not have a body.')
                    body = None
                else:
                    body = self.read_body()
                return self.json_reply(200, bridge.dispatch(self.command, self.path, body))
            except BridgeError as exc:
                return self.json_reply(exc.status, {'error': str(exc)})
            except TimeoutError:
                self.connection.settimeout(READ_TIMEOUT)
                return self.json_reply(408, {'error': 'The bridge request timed out.'})
            except Exception:
                return self.json_reply(503, {'error': 'The host bridge could not complete this operation.'})

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = handle_operation
    return Handler


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = MAX_HANDLERS

    def __init__(self, address, handler):
        self.slots = threading.BoundedSemaphore(MAX_HANDLERS)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.settimeout(.1)
                body = b'{"error":"Bridge request capacity reached. Retry shortly."}'
                request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: '
                                + str(len(body)).encode() + b'\r\n\r\n' + body)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass  # No request data or exception payloads enter logs.


def make_server(bridge, host='127.0.0.1', port=8792):
    return BridgeServer((host, port), make_handler(bridge))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1', help='Explicit host interface; never expose this as the browser UI.')
    parser.add_argument('--port', default=8792, type=int)
    args = parser.parse_args(argv)
    try:
        bridge = Bridge(os.environ.get('DND_BRIDGE_TOKEN'), model_url=os.environ.get('DND_MODEL_URL', 'http://127.0.0.1:8081/v1'),
                        model_name=os.environ.get('DND_MODEL_NAME', 'nemotron-3.5-bolt-e4b-q4km'))
    except ValueError as exc:
        parser.error(str(exc))
    server = make_server(bridge, args.host, args.port)  # Reserve port before starting hardware.
    speech = None
    previous = signal.getsignal(signal.SIGTERM)

    def stop(signum, frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, stop)
    try:
        from speech import audio
        bridge.audio = audio
        if os.environ.get('DND_SPEECH', '1') != '0':
            from speech import Speech
            try:
                speech = Speech()
                bridge.speech = speech
            except Exception:
                # A missing speech environment must not prevent local narration.
                bridge.speech_error = 'Host speech could not start. Check its configured environment.'
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if speech is not None:
            speech.close()
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    main()
