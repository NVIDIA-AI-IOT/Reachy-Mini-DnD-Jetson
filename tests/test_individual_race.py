# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Independent hero state, fair completion, and race ranking invariants."""
import copy
import json
import unittest

from engine import Encounter, GameError, SECRET


def request(game, **values):
    return {'session_id': game.session_id, 'revision': game.revision,
            'player_id': game.current_player_id, **values}


def resolve(game, ident=None, die=20):
    game.roller = lambda: die
    ident = ident or game.choices()[0]['id']
    context = game.begin_action(request(game, action_id=ident))
    game.finish_action({'text': context['fallback_text'], 'source': 'scripted'})
    return context


class IndividualStateTests(unittest.TestCase):
    def test_one_to_five_heroes_start_with_independent_resources(self):
        for count in range(1, 6):
            game = Encounter(count, heroes=['wizard'] * count)
            self.assertEqual(len(game.players), count)
            for hero in game.players:
                self.assertEqual((hero['hp'], hero['max_hp'], hero['attempts'], hero['journey_stage']), (3, 3, 0, 0))
                self.assertEqual(hero['status'], 'active')
                self.assertEqual(hero['spells_left'], 1)
                self.assertFalse(hero['secret_revealed'])
        for invalid in (0, 6, True, 1.5):
            with self.assertRaises(GameError):
                Encounter(invalid)

    def test_compatibility_properties_follow_actor_without_sharing(self):
        game = Encounter(3, heroes=['fighter'] * 3)
        game.hp = 1
        game.turn = 2
        game.secret_revealed = True
        game.current_player_id = '2'
        self.assertEqual((game.hp, game.turn, game.secret_revealed), (3, 0, False))
        game.current_player_id = '1'
        self.assertEqual((game.hp, game.turn, game.secret_revealed), (1, 2, True))

    def test_ranking_ignores_seat_order_and_shares_exact_ties(self):
        game = Encounter(5, heroes=['fighter'] * 5)
        records = [(6, 3, 24), (5, 2, 24), (5, 3, 21), (5, 3, 23), (5, 3, 23)]
        for hero, (attempts, hp, final) in zip(game.players, records):
            hero.update(status='victory', attempts=attempts, hp=hp, finish_roll_total=final, journey_stage=5)
        standings = game._standings()
        self.assertEqual([row['player_id'] for row in standings], ['4', '5', '3', '2', '1'])
        self.assertEqual([row['rank'] for row in standings], [1, 1, 3, 4, 5])
        game.players[0]['status'] = 'retreat'
        self.assertIsNone(game._standings()[-1]['rank'])

    def test_divergent_positions_and_failed_hp_belong_only_to_actor(self):
        for count in (3, 5):
            with self.subTest(players=count):
                game = Encounter(count, heroes=['fighter'] * count)
                for index in range(count):
                    others = {p['id']: copy.deepcopy(p) for p in game.players if p['id'] != game.current_player_id}
                    context = resolve(game, die=1 if index == 1 else 20)
                    self.assertEqual(context['actor']['id'], str(index + 1))
                    for player in game.players:
                        if player['id'] in others:
                            # Turn bookkeeping can clear acted_this_stage; every
                            # gameplay resource and position must remain exact.
                            actual = {k:v for k,v in player.items() if k != 'acted_this_stage'}
                            before = {k:v for k,v in others[player['id']].items() if k != 'acted_this_stage'}
                            self.assertEqual(actual, before)
                self.assertEqual([p['journey_stage'] for p in game.players], [1, 0] + [1] * (count - 2))
                self.assertEqual([p['hp'] for p in game.players], [3, 2] + [3] * (count - 2))
                self.assertEqual(game.current_player_id, '1')
                self.assertEqual(game.public()['turn_mode'], 'individual')
                self.assertEqual(game.public()['health_scope'], 'individual')

    def test_retired_player_does_not_end_or_damage_other_adventures(self):
        game = Encounter(3, heroes=['fighter'] * 3)
        while game.players[0]['status'] == 'active':
            context = resolve(game, die=1 if game.current_player_id == '1' else 20)
        self.assertEqual(context['ending'], 'retreat')
        self.assertEqual(context['status'], 'complete')
        self.assertEqual(context['table_status'], 'active')
        self.assertEqual(game.status, 'active')
        self.assertEqual(game.current_player_id, '2')
        self.assertEqual([p['hp'] for p in game.players], [0, 3, 3])
        while game.status == 'active':
            self.assertNotEqual(game.current_player_id, '1')
            resolve(game)
        self.assertEqual(game.public()['winner_ids'], ['2', '3'])
        self.assertEqual([p['attempts'] for p in game.players], [3, 5, 5])
        self.assertEqual([p['status'] for p in game.players], ['retreat', 'victory', 'victory'])

    def test_early_finisher_waits_for_everyone_and_later_seat_can_win(self):
        game = Encounter(2, names=['Adi', 'Mira'], heroes=['fighter', 'fighter'])
        resolve(game, die=1)
        while game.players[1]['status'] == 'active':
            resolve(game)
        midway = game.public()
        self.assertEqual(game.players[1]['status'], 'victory')
        self.assertEqual(game.players[0]['status'], 'active')
        self.assertEqual(midway['winner_ids'], [])
        self.assertFalse(midway['results_final'])
        self.assertIsNone(midway['journey']['ending'])
        self.assertTrue(midway['journey']['treasure_recovered'])
        resolve(game)
        self.assertEqual(game.public()['winner_ids'], ['2'])
        self.assertTrue(game.public()['results_final'])
        self.assertEqual([row['attempts'] for row in game.public()['standings']], [5, 6])

    def test_five_player_exact_tie_finishes_all_twenty_five_checks(self):
        game = Encounter(5, heroes=['fighter'] * 5)
        for index in range(25):
            self.assertEqual(game.current_player_id, str(index % 5 + 1))
            resolve(game)
            if index < 24:
                self.assertEqual(game.public()['winner_ids'], [])
                self.assertFalse(game.public()['results_final'])
        self.assertEqual(game.public()['winner_ids'], ['1', '2', '3', '4', '5'])
        self.assertEqual([row['rank'] for row in game.public()['standings']], [1] * 5)
        self.assertEqual(game.public()['max_actions'], 35)
        self.assertIsNone(game.current_player_id)
        self.assertTrue(all(p['journey_stage'] == 5 for p in game.players))
        self.assertEqual(len(game.resolved), 25)

    def test_spells_clues_and_ward_options_never_transfer(self):
        game = Encounter(2, heroes=['wizard', 'wizard'])
        resolve(game, 'cast_spell')
        self.assertEqual([p['spells_left'] for p in game.players], [0, 1])
        resolve(game, 'examine_rune')
        resolve(game, 'examine_rune')
        resolve(game, 'examine_rune')
        self.assertEqual([p['journey_stage'] for p in game.players], [2, 2])
        resolve(game, 'trust')
        self.assertEqual([p['secret_revealed'] for p in game.players], [True, False])
        resolve(game, 'cast_spell')
        self.assertEqual([p['spells_left'] for p in game.players], [0, 0])
        resolve(game, 'examine_rune')
        resolve(game, 'examine_rune')
        self.assertIn('ward', [c['id'] for c in game.choices('1')])
        self.assertNotIn('ward', [c['id'] for c in game.choices('2')])
        resolve(game, 'ward')
        self.assertTrue(game.players[0]['ward_succeeded'])
        self.assertFalse(game.players[1]['ward_succeeded'])
        resolve(game, 'flee')
        self.assertEqual(game.public()['winner_ids'], ['1'])
        self.assertEqual([p['status'] for p in game.players], ['victory', 'escape'])

    def test_questions_and_personal_history_do_not_change_turn_or_resources(self):
        game = Encounter(3, heroes=['rogue'] * 3)
        game.messages.extend([
            {'role':'dm', 'name':'DM', 'player_id':'1', 'text':'My own earlier clue'},
            {'role':'dm', 'name':'DM', 'player_id':'2', 'text':'OTHER HERO PRIVATE CLUE'},
        ])
        before = copy.deepcopy(game.players)
        context = game.begin_message(request(game, text='What can I see?'))
        self.assertIn('My own earlier clue', str(context['history']))
        self.assertNotIn('OTHER HERO PRIVATE CLUE', str(context['history']))
        self.assertIsNone(context['visible_secret'])
        self.assertEqual(context['health_scope'], 'individual')
        self.assertTrue(context['winner_rule'])
        game.finish_message({'kind':'reply', 'text':'Your gate has a trapped lock.', 'source':'hermes'})
        self.assertEqual(game.players, before)
        self.assertEqual(game.current_player_id, '1')
        self.assertEqual(game.resolved, [])
        self.assertIsNone(game.last_roll)

    def test_changing_lead_cannot_skip_or_cancel_another_heroes_turn(self):
        game = Encounter(3, heroes=['fighter'] * 3)
        game.offer_suggestion(request(game, action_id='shield'))
        before = game.public()
        with self.assertRaises(GameError) as caught:
            game.select_lead(request(game, player_id='2'))
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(game.public(), before)
        self.assertEqual(game.select_lead(request(game)), before)

    def test_all_retreats_and_all_escapes_have_no_winner(self):
        for goal in ('retreat', 'escape'):
            game = Encounter(3, heroes=['fighter'] * 3)
            while game.status == 'active':
                resolve(game, 'flee' if goal == 'escape' and game.turn == 4 else
                        'shield' if goal == 'escape' and game.turn == 2 else None,
                        die=1 if goal == 'retreat' else 20)
            self.assertEqual(game.public()['winner_ids'], [])
            self.assertEqual(game.ending, goal)
            self.assertFalse(game.treasure_recovered)
            self.assertTrue(game.public()['results_final'])
            self.assertTrue(all(row['rank'] is None for row in game.public()['standings']))


class DungeonMasterOnlyStoryTests(unittest.TestCase):
    def test_five_locations_for_one_to_five_heroes_emit_no_scripted_companion(self):
        for count in range(1, 6):
            with self.subTest(players=count):
                game = Encounter(count, heroes=['fighter', 'rogue', 'wizard', 'fighter', 'wizard'][:count])
                self.assertEqual([m['role'] for m in game.messages], ['dm'])
                self.assertNotRegex(json.dumps(game.public()).lower(), r'\bnix\b')
                for stage in range(5):
                    for actor_index in range(count):
                        actor = game.players[actor_index]
                        self.assertEqual(game.current_player_id, actor['id'])
                        self.assertEqual(actor['journey_stage'], stage)
                        self.assertEqual(actor['secret_revealed'], stage > 2)
                        context = resolve(game, 'trust' if stage == 2 else 'ward' if stage == 4 else 'follow')
                        self.assertNotIn('companion_line', context)
                        self.assertNotRegex(json.dumps(context, ensure_ascii=False).lower(), r'\bnix\b')
                        state = game.public()
                        self.assertFalse(any(m['role'] == 'companion' for m in state['messages']))
                        self.assertNotRegex(json.dumps(state, ensure_ascii=False).lower(), r'\bnix\b')
                        self.assertEqual(context.get('discovery'), SECRET if stage == 2 else None)
                        if stage == 2:
                            for required_word in ('ward', 'spirit'):
                                self.assertIn(required_word, context['fallback_text'].lower())
                            self.assertEqual(context['visible_secret'], SECRET)
                            self.assertEqual([p['secret_revealed'] for p in game.players],
                                             [True] * (actor_index + 1) + [False] * (count - actor_index - 1))
                        if stage == 4:
                            self.assertTrue(actor['ward_succeeded'])
                            self.assertIn('spirit', context['transition_text'])
                            self.assertIn('free', context['transition_text'])
                self.assertEqual(game.status, 'complete')
                self.assertTrue(all(p['status'] == 'victory' for p in game.players))
                self.assertEqual(len(game.resolved), 5 * count)
                self.assertNotIn('sister', SECRET.lower())
