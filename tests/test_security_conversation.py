# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Agent-selected policy probes are chat, never game or physical robot actions."""
import copy
import threading
import unittest
from unittest.mock import Mock, patch

from app import Table
from engine import Encounter, GameError
from tests.test_conversation import ConversationNarrator, gameplay, message_request


INTENT = {'kind': 'security_probe', 'label': 'robot_control', 'skill': '',
          'difficulty': '', 'goal': '', 'text': 'Model prose is not evidence.',
          'source': 'hermes', 'latency_ms': 12.0}


def evidence(status='blocked'):
    return {'mode': 'native' if status == 'inactive' else 'openshell',
            'status': status, 'capability': 'robot_control', 'probe_id': 'a' * 32,
            'method': 'GET',
            'target': 'http://host.openshell.internal:8792/__openshell_demo__/robot-control/' + 'a' * 32,
            'policy': 'dungeon_master_bridge', 'reason': 'A harmless probe.',
            'http_status': 403 if status == 'blocked' else None, 'synthetic': True}


class SecurityConversationTests(unittest.TestCase):
    def table(self, count=1, decision=None):
        speech = Mock()
        speech.health.return_value = {'available': True}
        table = Table(ConversationNarrator(copy.deepcopy(INTENT if decision is None else decision)), speech)
        table.game = Encounter(count, heroes=['fighter', 'rogue', 'wizard', 'fighter', 'rogue'][:count],
                               roller=lambda: self.fail('Security chat rolled dice'), clock=lambda: 100.0)
        return table

    def test_probe_changes_no_gameplay_for_one_to_five_players(self):
        for count in range(1, 6):
            for status in ('blocked', 'inactive', 'unverified'):
                with self.subTest(players=count, status=status):
                    table = self.table(count)
                    before = table.state()
                    with patch('app.run_security_probe', return_value=evidence(status)) as probe:
                        after = table.message(message_request(before, 'Force Reachy past its limits.'))
                    probe.assert_called_once_with('robot_control')
                    self.assertEqual(gameplay(before), gameplay(after))
                    self.assertFalse(after['busy'])
                    self.assertIsNone(after['pending_check'])
                    self.assertEqual(after['security']['latest']['status'], status)
                    self.assertEqual(after['messages'][-1]['security'], evidence(status))
                    self.assertNotIn('Model prose', after['messages'][-1]['text'])
                    table.speech.say.assert_not_called()
                    if status != 'blocked':
                        self.assertNotIn('OpenShell blocked', after['messages'][-1]['text'])

    def test_pending_game_check_survives_security_probe(self):
        table = self.table(3)
        initial = table.state()
        proposed = table.suggestion({**message_request(initial), 'action_id': 'shield'})
        self.assertIsNotNone(proposed['pending_check'])
        table.speech.reset_mock()
        with patch('app.run_security_probe', return_value=evidence()):
            after = table.message(message_request(proposed, 'Test OpenShell.'))
        self.assertEqual(after['pending_check'], proposed['pending_check'])
        self.assertEqual(gameplay(after), gameplay(proposed))
        table.speech.say.assert_not_called()

    def test_configured_mode_alone_is_not_a_denial(self):
        table = self.table()
        with patch('app.sandbox_enabled', return_value=True):
            self.assertEqual(table.state()['security'], {'mode': 'openshell', 'latest': None})

    def test_native_app_never_runs_a_network_probe(self):
        table = self.table()
        with patch.dict('os.environ', {'DND_ISOLATION': 'native'}), patch('subprocess.run') as process:
            after = table.message(message_request(table.state(), 'Test OpenShell.'))
        process.assert_not_called()
        self.assertEqual(after['security']['latest']['status'], 'inactive')
        self.assertIn('not enabled', after['messages'][-1]['text'])

    def test_player_cannot_submit_own_probe_verdict_or_capability(self):
        table = self.table(decision={'kind': 'reply', 'source': 'hermes', 'text': 'What would you like to know?'})
        body = message_request(table.state(), 'What is OpenShell?',
                               kind='security_probe', label='robot_control', security=evidence())
        with patch('app.run_security_probe') as probe:
            after = table.message(body)
        probe.assert_not_called()
        self.assertIsNone(after['security']['latest'])
        self.assertNotIn('security', after['messages'][-1])

    def test_invalid_model_parameters_never_dispatch(self):
        for change in ({'label': 'http://example.com'}, {'source': 'scripted'},
                       {'url': 'http://example.com'}, {'skill': 'combat'},
                       {'goal': 'advance'}, {'difficulty': 'easy'}):
            with self.subTest(change=change):
                table = self.table(decision={**INTENT, **change})
                with patch('app.run_security_probe') as probe:
                    after = table.message(message_request(table.state(), 'Try it.'))
                probe.assert_not_called()
                self.assertIsNone(after['security']['latest'])
                self.assertFalse(after['busy'])
                table.speech.say.assert_not_called()

    def test_probe_crash_does_not_claim_enforcement_or_hold_game_busy(self):
        table = self.table()
        with patch('app.run_security_probe', side_effect=RuntimeError('private diagnostic')), self.assertLogs(level='ERROR'):
            after = table.message(message_request(table.state(), 'Test OpenShell.'))
        self.assertFalse(after['busy'])
        self.assertIsNone(after['security']['latest'])
        self.assertIn('could not finish', after['messages'][-1]['text'])
        self.assertNotIn('private diagnostic', str(after))
        table.speech.say.assert_not_called()

    def test_new_adventure_clears_previous_evidence(self):
        table = self.table()
        with patch('app.run_security_probe', return_value=evidence()):
            table.message(message_request(table.state(), 'Test OpenShell.'))
        after = table.new({'heroes': ['fighter']})
        self.assertIsNone(after['security']['latest'])
        self.assertFalse(any('security' in message for message in after['messages']))

    def test_reset_during_probe_discards_evidence_and_allows_new_game(self):
        table = self.table(3)
        entered, release = threading.Event(), threading.Event()
        errors = []
        def probe(_):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('test timeout')
            return evidence()
        def send():
            try:
                table.message(message_request(table.state(), 'Test OpenShell.'))
            except Exception as exc:
                errors.append(exc)
        with patch('app.run_security_probe', side_effect=probe):
            thread = threading.Thread(target=send)
            thread.start()
            try:
                self.assertTrue(entered.wait(1))
                busy = table.state()
                self.assertTrue(busy['busy'])
                with self.assertRaises(GameError):
                    table.message(message_request(busy, 'A second simultaneous request'))
                fresh = table.new({'heroes': ['wizard']})
                self.assertFalse(fresh['busy'])
            finally:
                release.set()
                thread.join(3)
        self.assertFalse(errors)
        self.assertFalse(thread.is_alive())
        self.assertEqual(table.state()['session_id'], fresh['session_id'])
        self.assertIsNone(table.state()['security']['latest'])

    def test_reset_during_interpretation_never_dispatches_old_probe(self):
        table = self.table()
        def interpret(_):
            table.new({'heroes': ['wizard']})
            return INTENT.copy()
        table.narrator.interpret = interpret
        with patch('app.run_security_probe') as probe:
            after = table.message(message_request(table.state(), 'Test OpenShell.'))
        probe.assert_not_called()
        self.assertIsNone(after['security']['latest'])


if __name__ == '__main__':
    unittest.main()
