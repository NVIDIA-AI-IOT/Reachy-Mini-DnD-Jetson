# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sandbox access to the trusted host's explicitly allowed capabilities."""
import json
import os
import threading
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from speech.audio import AudioError
from speech.cues import valid_cue


BRIDGE_URL = 'http://host.openshell.internal:8792'


def sandbox_enabled():
    mode = os.environ.get('DND_ISOLATION', 'native')
    if mode not in ('native', 'openshell'):
        raise ValueError('DND_ISOLATION must be native or openshell.')
    return mode == 'openshell'


class BridgeClient:
    def __init__(self):
        self.url = os.environ.get('DND_BRIDGE_URL', BRIDGE_URL).rstrip('/')
        # There is one trusted capability service, never a player-selected URL.
        if self.url != BRIDGE_URL:
            raise ValueError('OpenShell bridge must be ' + BRIDGE_URL)
        self.token = os.environ.get('DND_BRIDGE_TOKEN', '')
        if not 32 <= len(self.token) <= 512 or not self.token.isascii() or any(c.isspace() for c in self.token):
            raise ValueError('OpenShell requires a bridge token of at least 32 characters.')

    def policy_snapshot(self):
        """Fetch sanitized observation data, with no caller-controlled path."""
        return self.request('/observer/policy', timeout=.7)

    def request(self, path, body=None, timeout=2):
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.url + path, data=data, headers={
            'Authorization': 'Bearer ' + self.token,
            'Content-Type': 'application/json',
        })
        try:
            with urlopen(request, timeout=timeout) as response:
                raw = response.read(65537)
                if len(raw) > 65536:
                    raise ValueError('Oversized bridge response')
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    raise ValueError('Invalid bridge response')
                return payload
        except HTTPError as exc:
            # Do not copy a remote response or credentials into the browser/logs.
            raise AudioError('OpenShell bridge rejected this request.', status=exc.code if exc.code in (400, 409, 429) else 503) from None
        except (OSError, ValueError, URLError):
            raise AudioError('OpenShell bridge is unavailable. Check the host bridge and policy.') from None


class RemoteSpeech:
    def __init__(self, client=None):
        self.client = client or BridgeClient()
        self._lock = threading.RLock()
        self._session = None
        self._desired_session = None
        self._instance = None
        self._closed = False

    def health(self):
        with self._lock:
            if self._closed:
                return {'available': False, 'error': 'Reachy speech is closed.'}
            try:
                result = self.client.request('/speech/health', timeout=.7)
                if result.get('available') is not True:
                    return {'available': False, 'error': 'Reachy speech is unavailable at the host bridge.'}
                if (self._session != self._desired_session or not self._instance
                        or result.get('instance_id') != self._instance):
                    return {'available': False, 'error': 'Speech is reconnecting to this adventure. The next reply will retry the connection.'}
                return {'available': True, 'error': None}
            except AudioError as exc:
                return {'available': False, 'error': str(exc)}

    @property
    def available(self):
        return self.health()['available']

    def say(self, session_id, text, *, cue='speaking'):
        if not valid_cue(cue):
            return False
        with self._lock:
            if self._closed or session_id != self._desired_session:
                return False
            state = self.client.request('/speech/health', timeout=.7)
            if state.get('available') is not True:
                return False
            if self._session != session_id or state.get('instance_id') != self._instance:
                # A restarted bridge has no session. Rebind only this client's
                # current adventure; never replay an ambiguously delivered say.
                if not self.cancel(session_id):
                    return False
            body = {'session_id': session_id, 'text': text}
            if cue != 'speaking':
                body['cue'] = cue
            return self.client.request('/speech/say', body).get('accepted') is True

    def cancel(self, session_id):
        with self._lock:
            if self._closed:
                return False
            self._desired_session = session_id
            self._session = None
            result = self.client.request('/speech/cancel', {'session_id': session_id})
            instance = result.get('instance_id')
            if result.get('accepted') is True and isinstance(instance, str) and instance:
                self._session = session_id
                self._instance = instance
                return True
            return False

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.client.request('/speech/cancel', {'session_id': uuid.uuid4().hex})
            except AudioError:
                pass


class RemoteAudio:
    AudioError = AudioError

    def __init__(self, client=None):
        self.client = client or BridgeClient()

    def get_state(self):
        return self.client.request('/audio', timeout=12)

    def get_outputs(self):
        return self.client.request('/audio/outputs', timeout=12)

    def select_output(self, output_id):
        if not isinstance(output_id, str) or len(output_id) > 80:
            raise AudioError('Choose a speaker from the available outputs.', status=400)
        return self.client.request('/audio/outputs', {'output_id': output_id}, timeout=12)

    def set_volume(self, value, output_id=None):
        if type(value) is not int or not 0 <= value <= 100:
            raise AudioError('Volume must be a whole number from 0 to 100.', status=400)
        body = {'volume': value}
        if output_id is not None:
            body['output_id'] = output_id
        return self.client.request('/audio', body, timeout=12)
