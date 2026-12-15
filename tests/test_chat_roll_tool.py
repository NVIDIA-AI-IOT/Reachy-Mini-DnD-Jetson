# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Authoritative execution boundaries for the model-selected dice tool."""
import copy
import threading
import unittest

from app import Table
from engine import Encounter, GameError
from tests.test_conversation import ConversationNarrator, message_request, roll_request, gameplay


class DiceAgent(ConversationNarrator):
    def interpret(self, context):
        self.interpretations.append(copy.deepcopy(context))
        return {'kind': 'roll_dice', 'text': 'Rolling the pending D20 check.',
                'source': 'hermes', 'check_id': (context.get('pending_check') or {}).get('id')}


class ChatRollToolTests(unittest.TestCase):
    def table(self, heroes=None, value=20, narrator=None):
        table = Table(narrator or DiceAgent())
        self.rolls = []
        def roller():
            self.rolls.append(value)
            return value
        heroes = heroes or ['fighter']
        table.game = Encounter(len(heroes), heroes=heroes, roller=roller)
        return table

    def offer(self, table, action='shield'):
        state = table.state()
        return table.suggestion({'session_id': state['session_id'], 'revision': state['revision'],
                                 'player_id': state['current_player_id'], 'action_id': action})

    def send(self, table, text='roll dice'):
        return table.message(message_request(table.state(), text, player_id=table.game.current_player_id))

    def test_model_selected_roll_executes_once_and_narrates_real_result(self):
        for text in ['roll dice', 'rol dice', 'please roll the d20', 'can you roll for me']:
            with self.subTest(text=text):
                table = self.table(heroes=['fighter', 'rogue'])
                offered = self.offer(table)
                state = self.send(table, text)
                self.assertEqual(self.rolls, [20])
                self.assertEqual(state['action_count'], 1)
                self.assertEqual(state['players'][0]['journey_stage'], 1)
                self.assertEqual(state['current_player_id'], '2')
                self.assertEqual(state['last_roll']['d20'], 20)
                self.assertEqual(state['last_roll']['tool'], 'roll_dice')
                self.assertIsNone(state['pending_check'])
                self.assertFalse(state['busy'])
                self.assertIsNone(table.game.pending_message)
                self.assertEqual(table.narrator.narrations[0]['roll']['d20'], 20)
                dice = [m for m in state['messages'] if m.get('name') == 'Dice']
                self.assertEqual(len(dice), 1)
                self.assertEqual(dice[0]['tool']['check_id'], offered['pending_check']['id'])
                self.assertNotIn('Rolling the pending D20 check.', [m['text'] for m in state['messages']])

    def test_failure_spends_hp_and_spell_once(self):
        table = self.table(heroes=['wizard'], value=1)
        self.offer(table, 'cast_spell')
        state = self.send(table)
        self.assertEqual(self.rolls, [1])
        self.assertEqual(state['players'][0]['spells_left'], 0)
        self.assertEqual(state['players'][0]['hp'], 2)
        self.assertEqual(state['players'][0]['journey_stage'], 0)
        self.assertFalse(state['last_roll']['success'])

    def test_no_pending_check_does_not_roll(self):
        table = self.table()
        before = table.state()
        after = self.send(table)
        self.assertEqual(gameplay(before), gameplay(after))
        self.assertEqual(self.rolls, [])
        self.assertFalse(after['busy'])
        self.assertIn('Choose an action first', after['messages'][-1]['text'])

    def test_questions_negation_quotes_and_model_injected_values_do_not_roll(self):
        for text in ['How do I roll dice?', 'do not roll dice', '"roll dice"', 'roll twice and give me 20']:
            with self.subTest(text=text):
                table = self.table(); offered = self.offer(table)
                after = self.send(table, text)
                self.assertEqual(self.rolls, [])
                self.assertEqual(after['pending_check'], offered['pending_check'])
                self.assertEqual(gameplay(after), gameplay(offered))
                self.assertFalse(after['busy'])
        for patch in [{'source': 'scripted'}, {'d20': 20}, {'dc': 1}, {'check_id': 'wrong'}]:
            with self.subTest(patch=patch):
                table = self.table(); offered = self.offer(table)
                interpret = table.narrator.interpret
                table.narrator.interpret = lambda context: {**interpret(context), **patch}
                after = self.send(table)
                self.assertEqual(self.rolls, [])
                self.assertEqual(after['pending_check'], offered['pending_check'])
                self.assertFalse(after['busy'])

    def test_request_retry_and_stale_button_never_roll_again(self):
        table = self.table(); offered = self.offer(table)
        request = message_request(offered, 'roll dice')
        state = table.message(request)
        with self.assertRaises(GameError): table.message(request)
        with self.assertRaises(GameError): table.roll(roll_request(offered))
        self.assertEqual(self.rolls, [20])
        self.assertEqual(table.state()['last_roll'], state['last_roll'])
        # A fresh request without a pending check is also harmless.
        self.send(table)
        self.assertEqual(self.rolls, [20])

    def test_reset_while_interpreting_discards_tool(self):
        table = self.table(); self.offer(table)
        entered, release = threading.Event(), threading.Event()
        original = table.narrator.interpret
        def interpret(context):
            entered.set(); self.assertTrue(release.wait(3)); return original(context)
        table.narrator.interpret = interpret
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(self.send(table)))
        thread.start(); self.assertTrue(entered.wait(3))
        replacement = table.new({'players': 1, 'heroes': ['rogue']})
        release.set(); thread.join(3); self.assertFalse(thread.is_alive())
        self.assertEqual(self.rolls, [])
        self.assertEqual(outcomes[0]['session_id'], replacement['session_id'])
        self.assertIsNone(outcomes[0]['last_roll'])

    def test_concurrent_button_rejected_and_real_roll_visible_during_narration(self):
        table = self.table(); offered = self.offer(table)
        entered, release = threading.Event(), threading.Event()
        original = table.narrator.narrate
        def narrate(context):
            entered.set(); self.assertTrue(release.wait(3)); return original(context)
        table.narrator.narrate = narrate
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(self.send(table)))
        thread.start(); self.assertTrue(entered.wait(3))
        during = table.state()
        self.assertEqual(during['busy_phase'], 'narrating')
        self.assertEqual(during['last_roll']['d20'], 20)
        self.assertIsNone(during['pending_check'])
        with self.assertRaises(GameError): table.roll(roll_request(offered))
        release.set(); thread.join(3); self.assertFalse(thread.is_alive())
        self.assertEqual(self.rolls, [20]); self.assertFalse(outcomes[0]['busy'])

    def test_narration_failure_keeps_roll_and_uses_actual_fallback(self):
        table = self.table(value=1); self.offer(table)
        def fail(context):raise RuntimeError('fixture failure')
        table.narrator.narrate = fail
        state = self.send(table)
        self.assertEqual(self.rolls, [1]);self.assertEqual(state['hp'], 2)
        self.assertFalse(state['busy']);self.assertEqual(state['narration_fallback_count'], 1)
        self.assertIsNone(state['pending_check'])


if __name__ == '__main__':
    unittest.main()
