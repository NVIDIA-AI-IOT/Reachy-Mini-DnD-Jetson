# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The sandbox client must never fall back to local device access."""
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from guardrails.client import BridgeClient, RemoteAudio, RemoteSpeech, sandbox_enabled
from hermes.narrator import HermesNarrator
from speech.audio import AudioError


ENV = {'DND_ISOLATION': 'openshell', 'DND_BRIDGE_TOKEN': 'x' * 64,
       'DND_BRIDGE_URL': 'http://host.openshell.internal:8792',
       'DND_MODEL_URL': 'http://host.openshell.internal:8792/v1'}


class GuardrailClientTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, ENV)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_fixed_bridge_and_token_required(self):
        BridgeClient()
        for url in ('http://example.com:8792', 'http://127.0.0.1:8000',
                    'http://host.openshell.internal:8792/anything',
                    'http://host.openshell.internal:8792?secret=1'):
            with self.subTest(url=url), patch.dict(os.environ, {'DND_BRIDGE_URL': url}), self.assertRaises(ValueError):
                BridgeClient()
        for token in ('', 'short', 'x' * 40 + '\n'):
            with self.subTest(token_length=len(token)), patch.dict(os.environ, {'DND_BRIDGE_TOKEN': token}), self.assertRaises(ValueError):
                BridgeClient()

    def test_unknown_mode_is_not_native_fallback(self):
        with patch.dict(os.environ, {'DND_ISOLATION': 'opneshell'}), self.assertRaises(ValueError):
            sandbox_enabled()

    def test_request_is_authenticated_and_bounded(self):
        response = Mock()
        response.read.return_value = b'{"accepted": true}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch('guardrails.client.urlopen', return_value=response) as request:
            result = BridgeClient().request('/speech/cancel', {'session_id': 'session'})
        self.assertTrue(result['accepted'])
        req = request.call_args.args[0]
        self.assertEqual(req.full_url, ENV['DND_BRIDGE_URL'] + '/speech/cancel')
        self.assertEqual(req.get_header('Authorization'), 'Bearer ' + ENV['DND_BRIDGE_TOKEN'])
        self.assertEqual(json.loads(req.data), {'session_id': 'session'})
        self.assertEqual(response.read.call_args.args[0], 65537)
        self.assertEqual(request.call_args.kwargs['timeout'], 2)

    def test_policy_snapshot_is_one_fixed_read_only_capability(self):
        client = BridgeClient()
        with patch.object(client, 'request', return_value={'status': 'unavailable'}) as request:
            self.assertEqual(client.policy_snapshot(), {'status': 'unavailable'})
        request.assert_called_once_with('/observer/policy', timeout=.7)

    def test_network_and_policy_failure_do_not_leak_remote_details(self):
        for failure in (URLError('sensitive upstream information'),
                        HTTPError('http://private', 403, 'secret response', {}, None)):
            with self.subTest(error=type(failure).__name__), patch('guardrails.client.urlopen', side_effect=failure):
                with self.assertRaises(AudioError) as exc:
                    BridgeClient().request('/audio')
            self.assertEqual(exc.exception.status, 503)
            self.assertNotIn('sensitive', str(exc.exception))
            self.assertNotIn('secret', str(exc.exception))

    def test_speech_session_reset_and_shutdown_use_only_remote_capabilities(self):
        client = Mock()
        client.request.return_value = {'accepted': True, 'available': True, 'instance_id': 'bridge-one'}
        speech = RemoteSpeech(client)
        self.assertFalse(speech.say('old', 'not committed'))
        self.assertTrue(speech.cancel('one'))
        self.assertTrue(speech.say('one', 'Welcome.'))
        self.assertTrue(speech.cancel('two'))
        self.assertFalse(speech.say('one', 'late result'))
        speech.close()
        count = client.request.call_count
        speech.close()
        self.assertFalse(speech.say('two', 'closed'))
        self.assertEqual(client.request.call_count, count)
        self.assertFalse(speech.health()['available'])
        self.assertTrue(all(call.args[0] in ('/speech/say', '/speech/cancel', '/speech/health')
                            for call in client.request.call_args_list))

    def test_failed_reset_and_bridge_restart_rebind_only_the_current_adventure(self):
        client = Mock()
        client.request.side_effect = AudioError('offline')
        speech = RemoteSpeech(client)
        with self.assertRaises(AudioError):
            speech.cancel('current')
        client.request.side_effect = None
        client.request.return_value = {'accepted': True, 'available': True, 'instance_id': 'bridge-one'}
        self.assertFalse(speech.health()['available'])
        self.assertTrue(speech.say('current', 'Recovered.'))
        self.assertTrue(speech.health()['available'])
        client.request.return_value = {'accepted': True, 'available': True, 'instance_id': 'bridge-two'}
        self.assertFalse(speech.health()['available'])
        self.assertFalse(speech.say('old', 'Late reply.'))
        client.request.reset_mock()
        self.assertTrue(speech.say('current', 'New bridge.'))
        paths = [call.args[0] for call in client.request.call_args_list]
        self.assertEqual(paths, ['/speech/health', '/speech/cancel', '/speech/say'])
        self.assertEqual(client.request.call_args_list[1].args[1], {'session_id': 'current'})

    def test_ambiguous_speech_delivery_is_never_retried(self):
        client = Mock()
        client.request.return_value = {'accepted': True, 'available': True, 'instance_id': 'bridge-one'}
        speech = RemoteSpeech(client)
        speech.cancel('current')
        client.request.side_effect = [{'available': True, 'instance_id': 'bridge-one'}, AudioError('timeout')]
        with self.assertRaises(AudioError):
            speech.say('current', 'Only once.')
        self.assertEqual(client.request.call_count, 3)

    def test_denied_cancel_does_not_authorize_new_session(self):
        client = Mock()
        client.request.return_value = {'accepted': False}
        speech = RemoteSpeech(client)
        self.assertFalse(speech.cancel('one'))
        self.assertFalse(speech.say('one', 'not accepted'))
        self.assertEqual(client.request.call_count, 2)
        self.assertFalse(any(call.args[0] == '/speech/say' for call in client.request.call_args_list))

    def test_unavailable_bridge_does_not_spawn_native_speech(self):
        client = Mock()
        client.request.side_effect = AudioError('Bridge blocked')
        with patch('speech.client.subprocess.Popen') as native:
            speech = RemoteSpeech(client)
            self.assertFalse(speech.health()['available'])
            self.assertIn('Bridge blocked', speech.health()['error'])
            speech.close()
        native.assert_not_called()

    def test_volume_is_remote_and_invalid_values_never_leave_sandbox(self):
        client = Mock()
        audio = RemoteAudio(client)
        for value in (True, '80', 101, -1, None):
            with self.subTest(value=value), self.assertRaises(AudioError):
                audio.set_volume(value)
        client.request.assert_not_called()
        audio.set_volume(40)
        client.request.assert_called_once_with('/audio', {'volume': 40}, timeout=12)

    def test_remote_outputs_use_only_fixed_routes_and_bind_volume_to_selection(self):
        client = Mock()
        audio = RemoteAudio(client)
        audio.get_outputs()
        client.request.assert_called_with('/audio/outputs', timeout=12)
        identity = 'usb:' + 'a' * 64
        audio.select_output(identity)
        client.request.assert_called_with('/audio/outputs', {'output_id': identity}, timeout=12)
        audio.set_volume(35, output_id=identity)
        client.request.assert_called_with('/audio', {'volume': 35, 'output_id': identity}, timeout=12)

    def test_narrator_only_accepts_designated_model_bridge(self):
        narrator = HermesNarrator()
        self.assertEqual(narrator.bridge.url, ENV['DND_BRIDGE_URL'])
        for url in ('http://127.0.0.1:8081/v1', 'http://external.example/v1',
                    ENV['DND_MODEL_URL'] + '/escape'):
            with self.subTest(url=url), patch.dict(os.environ, {'DND_MODEL_URL': url}), self.assertRaises(ValueError):
                HermesNarrator()
        with patch.dict(os.environ, {'DND_ISOLATION': 'native'}), self.assertRaises(ValueError):
            HermesNarrator()

    def test_narrator_child_receives_bridge_auth_and_proxy_without_host_credentials(self):
        narrator = HermesNarrator()
        process = Mock(returncode=0, stdin=None, stdout=None)
        process.poll.return_value = 0
        process.communicate.return_value = ('{"text":"The gate opens."}', None)
        with patch.dict(os.environ, {'HTTP_PROXY': 'http://proxy:3128', 'AWS_SECRET_ACCESS_KEY': 'host-secret'}), \
             patch.object(narrator, 'health', return_value={'available': True}), \
             patch('hermes.narrator.subprocess.Popen', return_value=process) as launch:
            narrator._request({'fallback_text': 'The gate opens.'}, __import__('time').monotonic(), task='narrate', budget=2800)
        env = launch.call_args.kwargs['env']
        self.assertEqual(env['DND_MODEL_API_KEY'], ENV['DND_BRIDGE_TOKEN'])
        self.assertEqual(env['HTTP_PROXY'], 'http://proxy:3128')
        self.assertNotIn('AWS_SECRET_ACCESS_KEY', env)


if __name__ == '__main__':
    unittest.main()
