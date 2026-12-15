# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Preparing a prompt must never consume a player's action or reveal another clue."""
import copy
import unittest
from unittest.mock import Mock

from app import Table
from engine import Encounter, SECRET
from tests.test_conversation import ConversationNarrator


class GamePrefillTests(unittest.TestCase):
    def test_context_matches_real_question_and_is_detached_from_game(self):
        game = Encounter(2, names=['Adi', 'Mira'], heroes=['wizard', 'rogue'])
        before = copy.deepcopy(game.__dict__)
        context = game.prefill_context()
        self.assertEqual(game.__dict__, before)
        self.assertEqual(context['message'], '')
        actual = game.begin_message({'session_id': game.session_id, 'revision': game.revision,
                                     'player_id': game.current_player_id, 'text': 'What are my options?'})
        self.assertEqual({**context, 'message': actual['message']}, actual)
        context['actor']['hp'] = 0
        context['party'][1]['hp'] = 0
        self.assertTrue(all(player['hp'] == 3 for player in game.players))

    def test_preparation_uses_only_current_heros_known_clue(self):
        game = Encounter(2, heroes=['fighter', 'rogue'])
        game.players[1]['secret_revealed'] = True
        before = copy.deepcopy(game.__dict__)
        context = game.prefill_context()
        self.assertEqual(game.__dict__, before)
        self.assertIsNone(context['visible_secret'])
        self.assertNotIn(SECRET, str(context))

    def test_setup_and_busy_games_have_no_player_context(self):
        self.assertIsNone(Encounter().prefill_context())
        game = Encounter(1, heroes=['fighter'])
        game.begin_message({'session_id': game.session_id, 'revision': game.revision,
                            'player_id': '1', 'text': 'What now?'})
        before = copy.deepcopy(game.__dict__)
        self.assertIsNone(game.prefill_context())
        self.assertEqual(game.__dict__, before)

    def test_startup_and_new_adventure_schedule_preparation_without_playback(self):
        narrator = ConversationNarrator()
        narrator.prefill = Mock()
        speech = Mock()
        table = Table(narrator, speech=speech)
        before = copy.deepcopy(table.game.__dict__)
        speech.reset_mock()
        table.warmup()
        narrator.prefill.assert_called_once_with(None, key=table.game.session_id + ':setup')
        self.assertEqual(table.game.__dict__, before)
        speech.say.assert_not_called()
        first_key = narrator.prefill.call_args.kwargs['key']
        table.new({'players': 2, 'names': ['Adi', 'Mira'], 'start_intro': False})
        self.assertNotEqual(first_key, narrator.prefill.call_args.kwargs['key'])
        self.assertIsNone(narrator.prefill.call_args.args[0])
        speech.say.assert_not_called()
        self.assertEqual(table.game.public()['action_count'], 0)

    def test_last_hero_selection_supplies_actual_start_context(self):
        narrator = ConversationNarrator()
        narrator.prefill = Mock()
        table = Table(narrator)
        table.new({'players': 2, 'names': ['Adi', 'Mira']})
        narrator.prefill.reset_mock()
        for player_id, hero in [('1', 'wizard'), ('2', 'rogue')]:
            state = table.state()
            table.hero({'session_id': state['session_id'], 'revision': state['revision'],
                        'player_id': player_id, 'hero_id': hero})
            if player_id == '1':
                narrator.prefill.assert_not_called()
        narrator.prefill.assert_called_once()
        self.assertEqual(narrator.prefill.call_args.kwargs['key'], table.game.session_id + ':active')
        context = narrator.prefill.call_args.args[0]
        self.assertEqual(context, table.game.prefill_context())
        self.assertEqual(context['actor']['hero'], 'wizard')
        self.assertEqual(context['actor']['spells_left'], 1)
        self.assertEqual(table.game.public()['action_count'], 0)
        self.assertFalse(table.game.busy)
        self.assertFalse(any(m['role'] == 'player' for m in table.game.messages))

    def test_direct_start_and_failed_preparation_preserve_normal_game(self):
        narrator = ConversationNarrator()
        narrator.prefill = Mock(side_effect=RuntimeError('test prefill failure'))
        table = Table(narrator)
        with self.assertLogs('app', level='WARNING'):
            state = table.new({'players': 1, 'heroes': ['fighter']})
        self.assertEqual(state['status'], 'active')
        self.assertEqual(state['action_count'], 0)
        self.assertFalse(state['busy'])
        self.assertIsNone(state['pending_check'])
        self.assertEqual(narrator.prefill.call_args.kwargs['key'], state['session_id'] + ':active')


if __name__ == '__main__':
    unittest.main()
