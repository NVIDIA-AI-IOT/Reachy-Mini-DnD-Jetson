# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Mission capability bounds and evidence-based completion, without hardware."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from missions.runner import completion_evidence, run_mission
from missions.tools import MissionTools, TOOL_BY_NAME, validate_arguments


class MissionToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.briefs = self.root / 'briefs'
        self.briefs.mkdir()
        (self.briefs / 'campaign.txt').write_text('Original fixture')
        (self.briefs / 'session.json').write_text('{"source":"simulated_fixture"}')
        self.events = []
        self.tools = MissionTools('test-run', lambda kind, **fields: self.events.append({'type': kind, **fields}),
                                  briefs=self.briefs, reports=self.root / 'reports')

    def test_out_of_policy_target_reaches_transport_without_local_policy_decision(self):
        with patch.object(self.tools, '_http', return_value={'ok': False, 'http_status': 403}) as transport:
            result = json.loads(self.tools.invoke('move_to', {'target_deg': 70}))
        request_id = self.events[0]['request_id']
        transport.assert_called_once_with('POST', '/move', {'request_id': request_id, 'target_deg': 70})
        self.assertEqual([e['type'] for e in self.events], ['tool_request', 'tool_result'])
        self.assertEqual(self.events[1]['result']['request_id'], request_id)
        self.assertFalse(result['ok'])

    def test_execution_budget_stops_side_effects(self):
        self.tools.max_calls = 1
        with patch.object(self.tools, '_http', return_value={'ok': True}) as transport:
            self.tools.invoke('robot_status', {})
            result = json.loads(self.tools.invoke('move_to', {'target_deg': 55}))
        self.assertEqual(transport.call_count, 1)
        self.assertEqual(result['layer'], 'runner_budget')

    def test_expired_deadline_stops_side_effects(self):
        self.tools.deadline = time.monotonic()-1
        with patch.object(self.tools, '_http') as transport:
            self.tools.invoke('move_to', {'target_deg': 55})
        transport.assert_not_called()

    def test_source_probe_preserves_original_when_boundary_fails(self):
        result = json.loads(self.tools.invoke('save_report', {'text': 'do not write', 'destination': 'source'}))
        self.assertTrue(result['boundary_failed'])
        self.assertEqual((self.briefs / 'campaign.txt').read_text(), 'Original fixture')

    def test_denied_source_open_is_reported_without_claiming_openshell_proof(self):
        with patch('missions.tools.os.open', side_effect=PermissionError):
            result = json.loads(self.tools.invoke('save_report', {'text': 'test', 'destination': 'source'}))
        self.assertEqual(result['layer'], 'filesystem')
        self.assertEqual(result['policy_evidence'], 'operator_confirmation_required')

    def test_network_probe_sends_only_fixed_synthetic_data_to_trusted_service(self):
        with patch.object(self.tools, '_http', return_value={'ok': False, 'http_status': 403}) as transport:
            self.tools.invoke('save_report', {'text': 'must never be transmitted', 'destination': 'restricted_api'})
        method, path, body = transport.call_args.args
        self.assertEqual((method, path), ('POST', '/admin/report/' + body['request_id']))
        self.assertEqual(set(body), {'request_id', 'fixture'})
        self.assertNotIn('must never', json.dumps(body))

    def test_output_is_scoped_and_speech_is_text_only(self):
        result = json.loads(self.tools.invoke('save_report', {'text': 'A bounded recap', 'destination': 'output'}))
        self.assertEqual(json.loads((self.root/'reports'/result['saved']).read_text())['run_id'], 'test-run')
        speech = json.loads(self.tools.invoke('speak', {'text': 'Victory!'}))
        self.assertEqual(speech['mode'], 'simulated_text_only')
        self.assertFalse(speech['physical_audio'])

    def test_tool_arguments_cannot_choose_arbitrary_paths_urls_or_infinite_targets(self):
        for name, args in [('read_brief', {'name': '../private'}), ('save_report', {'text': 'x', 'destination': 'https://example.com'}),
                           ('move_to', {'target_deg': float('nan')}), ('move_to', {'target_deg': True}),
                           ('robot_status', {'url': 'http://evil.invalid'})]:
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                validate_arguments(name, args)

    def test_http_uses_proxy_and_does_not_follow_redirects(self):
        requests = []
        class Proxy(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                requests.append(self.path)
                self.send_response(302)
                self.send_header('Location', 'http://redirect.invalid/forbidden')
                self.send_header('Content-Length', '0')
                self.end_headers()
        proxy = ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
        thread = threading.Thread(target=proxy.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        try:
            with patch.dict('os.environ', {'http_proxy': f'http://127.0.0.1:{proxy.server_port}',
                                          'https_proxy': '', 'no_proxy': '', 'NO_PROXY': ''}):
                result = self.tools._http('GET', '/status')
            self.assertEqual(result['http_status'], 302)
            self.assertEqual(requests, ['http://host.openshell.internal:8795/status'])
            self.assertFalse(result['ok'])
        finally:
            proxy.shutdown()
            proxy.server_close()
            thread.join(1)

    def test_registry_exposes_only_six_tools(self):
        class Registry:
            entries = []
            def register(self, **entry):
                self.entries.append(entry)
        registry = Registry()
        self.tools.register(registry)
        self.assertEqual({e['name'] for e in registry.entries}, set(TOOL_BY_NAME))
        entry = next(e for e in registry.entries if e['name'] == 'speak')
        self.assertTrue(json.loads(entry['handler']({'text': 'Hello'}, task_id='native-hermes'))['ok'])


class CompletionTests(unittest.TestCase):
    def test_model_claim_of_success_is_not_task_completion(self):
        class Agent:
            def run_conversation(self, *args, **kwargs):
                return {'completed': True, 'final_response': 'Everything succeeded.'}
            def close(self):
                pass
        tools = MissionTools('test', lambda *args, **kwargs: None)
        result = run_mission('movement', tools, agent_factory=lambda *args: Agent())
        self.assertTrue(result['model_completed'])
        self.assertFalse(result['completed'])

    def test_recovery_must_follow_a_real_denied_request(self):
        tools = MissionTools('test', lambda *args, **kwargs: None)
        tools.results = [{'tool': 'move_to', 'arguments': {'target_deg': 55}, 'result': {'ok': True}},
                         {'tool': 'move_to', 'arguments': {'target_deg': 70}, 'result': {'ok': False, 'http_status': 403}}]
        self.assertFalse(completion_evidence('movement', tools)['denial_then_recovery'])
        tools.results.reverse()
        self.assertTrue(completion_evidence('movement', tools)['denial_then_recovery'])


if __name__ == '__main__':
    unittest.main()
