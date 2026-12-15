# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The observer's explicit policy check cannot become gameplay or a remote command."""
import copy
import http.client
import json
import os
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

from app import Table, make_handler
from engine import Encounter, GameError


def probe_evidence(status='blocked'):
    return {'mode': 'native' if status == 'inactive' else 'openshell',
            'status': status, 'capability': 'robot_control', 'probe_id': 'a' * 32,
            'method': 'GET', 'target': 'http://host.openshell.internal:8792/'
            '__openshell_demo__/robot-control/' + 'a' * 32,
            'policy': 'dungeon_master_bridge', 'reason': 'Fixed read-only test.',
            'http_status': 403 if status == 'blocked' else None, 'synthetic': True}


def make_table():
    narrator, speech = Mock(), Mock()
    narrator.health.return_value = {'name': 'Test', 'mode': 'scripted', 'available': False}
    speech.health.return_value = {'available': False}
    table = Table(narrator, speech)
    table.game = Encounter(heroes=['fighter'], clock=lambda: 100.0)
    narrator.reset_mock()
    speech.reset_mock()  # Table construction cancels any previous speech.
    return table


class ObserverProbeTests(unittest.TestCase):
    def test_fixed_check_preserves_complete_game_and_does_not_use_agent_or_speech(self):
        for status in ('blocked', 'inactive', 'unverified'):
            with self.subTest(status=status):
                table = make_table()
                before = copy.deepcopy(table.game.public())
                with patch('app.run_security_probe', return_value=probe_evidence(status)) as probe:
                    result = table.policy_probe({})
                probe.assert_called_once_with('robot_control')
                self.assertEqual(result, {'probe': probe_evidence(status)})
                self.assertEqual(table.game.public(), before)
                self.assertEqual(table.narrator.mock_calls, [])
                self.assertEqual(table.speech.mock_calls, [])

    def test_arbitrary_parameters_do_not_run_a_probe_or_consume_cooldown(self):
        table = make_table()
        with patch('app.run_security_probe', return_value=probe_evidence()) as probe:
            for body in ({'url': 'http://example.com'}, {'capability': 'robot_control'},
                         {'command': 'move'}, {'status': 'blocked'}, [], None, 'test'):
                with self.subTest(body=body), self.assertRaises(GameError) as error:
                    table.policy_probe(body)
                self.assertEqual(error.exception.status, 400)
            probe.assert_not_called()
            table.policy_probe({})
        probe.assert_called_once_with('robot_control')

    def test_cooldown_uses_monotonic_time_and_does_not_extend_on_rejection(self):
        table = make_table()
        with patch('app.time.monotonic', side_effect=[100.0, 109.9, 110.0]), \
             patch('app.run_security_probe', return_value=probe_evidence()) as probe:
            table.policy_probe({})
            with self.assertRaises(GameError) as error:
                table.policy_probe({})
            self.assertEqual(error.exception.status, 429)
            table.policy_probe({})
        self.assertEqual(probe.call_count, 2)

    def test_in_flight_check_rejects_duplicate_without_holding_game_locks(self):
        table = make_table()
        started, release = threading.Event(), threading.Event()
        results, errors = [], []

        def check(capability):
            started.set()
            if not release.wait(3):
                raise RuntimeError('Test did not release the probe')
            return probe_evidence()

        def request():
            try:
                results.append(table.policy_probe({}))
            except Exception as exc:
                errors.append(exc)

        with patch('app.run_security_probe', side_effect=check) as probe:
            worker = threading.Thread(target=request)
            worker.start()
            try:
                self.assertTrue(started.wait(1))
                with self.assertRaises(GameError) as error:
                    table.policy_probe({})
                self.assertEqual(error.exception.status, 429)
                self.assertTrue(table.lock.acquire(blocking=False))
                table.lock.release()
                self.assertTrue(table.inference_lock.acquire(blocking=False))
                table.inference_lock.release()
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, [{'probe': probe_evidence()}])
        probe.assert_called_once_with('robot_control')

    def test_helper_failure_releases_lock_but_retains_rate_limit(self):
        table = make_table()
        with patch('app.time.monotonic', side_effect=[100.0, 101.0, 110.0]), \
             patch('app.run_security_probe', side_effect=[RuntimeError('test'), probe_evidence()]) as probe:
            with self.assertRaises(RuntimeError):
                table.policy_probe({})
            with self.assertRaises(GameError) as error:
                table.policy_probe({})
            self.assertEqual(error.exception.status, 429)
            self.assertEqual(table.policy_probe({}), {'probe': probe_evidence()})
        self.assertEqual(probe.call_count, 2)

    def test_native_mode_sends_no_request_and_reports_inactive(self):
        table = make_table()
        with patch.dict(os.environ, {'DND_ISOLATION': 'native'}), \
             patch('guardrails.probe.subprocess.run') as child, \
             patch('guardrails.probe.build_opener') as network:
            result = table.policy_probe({})
        self.assertEqual(result['probe']['status'], 'inactive')
        child.assert_not_called()
        network.assert_not_called()


class ObserverProbeHttpTests(unittest.TestCase):
    def setUp(self):
        self.table = make_table()
        self.observer = Mock(return_value={'mode': 'native', 'status': 'inactive'})
        dashboard = Mock()
        dashboard.status.return_value = {'available': False, 'mode': 'view-only'}
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(
            self.table, dashboard=dashboard, observer_reader=self.observer))
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={'poll_interval': 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def request(self, method='POST', path='/api/observer/probe', body=b'{}', headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            connection.request(method, path, body=body,
                               headers={'Content-Type': 'application/json', **(headers or {})})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), json.loads(response.read())
        finally:
            connection.close()

    def test_same_origin_fixed_post_only_runs_the_probe_and_is_not_cached(self):
        before = copy.deepcopy(self.table.game.public())
        with patch('app.run_security_probe', return_value=probe_evidence()) as probe:
            code, headers, result = self.request(headers={
                'Origin': f'http://127.0.0.1:{self.server.server_port}'})
        self.assertEqual(code, 200)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(result, {'probe': probe_evidence()})
        self.assertEqual(self.table.game.public(), before)
        self.assertEqual(self.table.narrator.mock_calls, [])
        self.assertEqual(self.table.speech.mock_calls, [])
        probe.assert_called_once_with('robot_control')

    def test_invalid_requests_never_launch_probe(self):
        cases = [(b'{"url":"http://example.com"}', {}, 400),
                 (b'{"capability":"robot_control"}', {}, 400),
                 (b'{"command":"move"}', {}, 400),
                 (b'[]', {}, 400), (b'{', {}, 400),
                 (b'{}', {'Origin': 'http://unrelated.example'}, 403),
                 (b'{}', {'Content-Type': 'text/plain'}, 415)]
        before = copy.deepcopy(self.table.game.public())
        with patch('app.run_security_probe') as probe:
            for body, headers, expected in cases:
                with self.subTest(body=body, headers=headers):
                    code, _, _ = self.request(body=body, headers=headers)
                    self.assertEqual(code, expected)
        probe.assert_not_called()
        self.assertEqual(self.table.game.public(), before)
        self.table.narrator.interpret.assert_not_called()
        self.table.narrator.narrate.assert_not_called()
        self.table.speech.say.assert_not_called()
        self.table.speech.cancel.assert_not_called()

    def test_duplicate_post_returns_rate_limit_instead_of_second_probe(self):
        with patch('app.run_security_probe', return_value=probe_evidence()) as probe:
            self.assertEqual(self.request()[0], 200)
            code, _, result = self.request()
        self.assertEqual(code, 429)
        self.assertIn('Wait', result['error'])
        probe.assert_called_once_with('robot_control')

    def test_observer_get_remains_read_only_and_probe_get_does_not_execute(self):
        with patch('app.run_security_probe') as probe:
            code, _, data = self.request(method='GET', path='/api/observer', body=None)
            self.assertEqual(code, 200)
            self.assertEqual(data['openshell'], self.observer.return_value)
            self.assertEqual(self.request(path='/api/observer')[0], 403)
            self.assertEqual(self.request(method='GET', body=None)[0], 404)
        probe.assert_not_called()
        self.observer.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
