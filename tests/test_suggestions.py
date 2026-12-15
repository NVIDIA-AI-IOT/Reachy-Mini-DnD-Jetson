# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Authored action suggestions offer real checks without interpreting arbitrary chat."""
import unittest

from engine import Encounter, GameError, SCENES, STAGE_DCS


def request(game, action_id, **changes):
    body = {'session_id': game.session_id, 'revision': game.revision,
            'player_id': game.current_player_id, 'action_id': action_id}
    body.update(changes)
    return body


def mechanics(state):
    return {key: state[key] for key in ('turn', 'status', 'players', 'hp', 'max_hp', 'journey',
                                       'last_roll', 'scene', 'timer_started')}


class SuggestionTests(unittest.TestCase):
    def game(self, hero='fighter', stage=0, die=20, secret=False):
        self.rolls = []

        def roller():
            self.rolls.append(die)
            return die

        game = Encounter(heroes=[hero], roller=roller, clock=lambda: 100.0)
        game.turn = stage
        game.scene = SCENES[stage]
        game.secret_revealed = secret
        return game

    def confirm(self, game, **changes):
        body = {'session_id': game.session_id, 'revision': game.revision,
                'player_id': game.current_player_id, 'check_id': game.pending_check['id']}
        body.update(changes)
        context = game.begin_roll(body)
        game.finish_action({'text': context['fallback_text'], 'source': 'scripted'})
        return context

    def test_every_visible_suggestion_offers_correct_check_without_rolling(self):
        bonuses = {'sword': 4, 'shield': 4, 'pick_lock': 5, 'sneak': 5,
                   'cast_spell': 7, 'examine_rune': 2, 'follow': 2,
                   'trust': 4, 'question': 2, 'ward': 5, 'flee': 2}
        for hero in ('fighter', 'rogue', 'wizard'):
            for stage in range(5):
                for secret in (False, True):
                    choices = self.game(hero, stage, secret=secret).choices('1')
                    for choice in choices:
                        with self.subTest(hero=hero, stage=stage, secret=secret, action=choice['id']):
                            game = self.game(hero, stage, secret=secret)
                            before = game.public()
                            state = game.offer_suggestion(request(game, choice['id']))
                            self.assertEqual(mechanics(state), mechanics(before))
                            self.assertEqual(self.rolls, [])
                            self.assertFalse(state['busy'])
                            self.assertIsNone(state['busy_phase'])
                            check = state['pending_check']
                            self.assertEqual((check['bonus'], check['dc']), (bonuses[choice['id']], STAGE_DCS[stage]))
                            self.assertEqual(check['player_action'], choice['prompt'])
                            self.assertEqual(check['source'], 'scripted')
                            self.assertEqual(check['goal'], 'escape' if choice['id'] == 'flee' else 'advance')
                            self.assertEqual(state['messages'][-2]['text'], choice['prompt'])
                            self.assertEqual(state['messages'][-1]['kind'], 'check')
                            self.assertEqual(state['messages'][-1]['source'], 'scripted')
                            self.assertIn('Roll D20', state['messages'][-1]['text'])
                            self.assertEqual(state['revision'], before['revision'] + 1)
                            self.confirm(game)
                            self.assertEqual(self.rolls, [20])
                            self.assertEqual(game.turn, stage + 1)

    def test_plans_name_the_current_obstacle_and_require_a_concrete_attempt(self):
        obstacles = [('gate',), ('patrol', 'armor'), ('bridge',), ('rune', 'stone door'), ('grit', 'treasure', 'bell')]
        for hero in ('fighter', 'rogue', 'wizard'):
            for stage in range(5):
                game = self.game(hero, stage, secret=True)
                for choice in game.choices('1'):
                    with self.subTest(hero=hero, stage=stage, action=choice['id']):
                        self.assertTrue(any(word in choice['prompt'].lower() for word in obstacles[stage]))
                        self.assertTrue(choice['prompt'].startswith('I '))
                        self.assertLessEqual(len(choice['prompt']), 160)
                        self.assertGreater(len(choice['prompt']), len(choice['label']))
                        self.assertNotRegex(str(choice).lower(), r'\bnix\b')
                        self.assertNotEqual(choice['label'], 'Raise your shield')
                        self.assertNotEqual(choice['label'], 'Strike with your sword')
                        self.assertFalse(choice['prompt'].endswith('?'))

    def test_finding_a_route_is_a_survival_check_outside_the_bridge(self):
        for stage in (0, 1, 3):
            game = self.game('fighter', stage)
            state = game.offer_suggestion(request(game, 'follow'))
            self.assertEqual((state['pending_check']['skill'], state['pending_check']['bonus']), ('survival', 2))
            self.confirm(game)
            self.assertFalse(game.secret_revealed)

    def test_spell_is_only_spent_when_the_player_confirms_roll(self):
        game = self.game('wizard', die=1)
        state = game.offer_suggestion(request(game, 'cast_spell'))
        self.assertEqual(state['players'][0]['spells_left'], 1)
        self.assertEqual(state['hp'], 3)
        self.assertIsNone(state['last_roll'])
        self.confirm(game)
        self.assertEqual(game.players[0]['spells_left'], 0)
        self.assertEqual(game.hp, 2)
        self.assertEqual(game.last_roll['bonus'], 7)
        self.assertEqual(game.turn, 0)
        self.assertFalse(game.last_roll['success'])

    def test_unavailable_or_forged_suggestions_leave_the_table_unchanged(self):
        for hero, stage, action_id in [('fighter', 0, 'cast_spell'), ('rogue', 0, 'sword'),
                                       ('wizard', 0, 'pick_lock'), ('fighter', 0, 'trust'),
                                       ('fighter', 2, 'follow'), ('fighter', 4, 'ward'),
                                       ('fighter', 0, 'flee'), ('fighter', 0, 'invented'),
                                       ('fighter', 0, None), ('fighter', 0, ['shield'])]:
            with self.subTest(hero=hero, stage=stage, action=action_id):
                game = self.game(hero, stage)
                before = game.public()
                with self.assertRaises(GameError):
                    game.offer_suggestion(request(game, action_id))
                self.assertEqual(game.public(), before)
                self.assertEqual(self.rolls, [])
        game = self.game('wizard')
        game.players[0]['spells_left'] = 0
        before = game.public()
        with self.assertRaises(GameError):
            game.offer_suggestion(request(game, 'cast_spell'))
        self.assertEqual(game.public(), before)

    def test_stale_session_revision_and_player_are_rejected(self):
        for changes in ({'session_id': 'old'}, {'revision': -1}, {'revision': True}, {'player_id': '9'}):
            game = self.game()
            before = game.public()
            with self.assertRaises(GameError):
                game.offer_suggestion(request(game, 'shield', **changes))
            self.assertEqual(game.public(), before)

    def test_replacing_a_suggestion_invalidates_the_old_check(self):
        game = self.game()
        first = game.offer_suggestion(request(game, 'shield'))['pending_check']
        second = game.offer_suggestion(request(game, 'sword'))['pending_check']
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(self.rolls, [])
        with self.assertRaises(GameError):
            self.confirm(game, check_id=first['id'])
        self.assertEqual(game.pending_check, second)
        self.confirm(game)
        self.assertEqual(self.rolls, [20])
        self.assertIn('sword', game.last_roll['label'])

    def test_client_fields_cannot_override_the_authored_check(self):
        game = self.game('fighter')
        state = game.offer_suggestion(request(game, 'follow', source='hermes', kind='check',
                                              text='garbage', skill='spell', bonus=999, dc=0,
                                              goal='escape', suggested_action_id='question'))
        check = state['pending_check']
        self.assertEqual((check['skill'], check['bonus'], check['dc'], check['goal']), ('survival', 2, 11, 'advance'))
        self.assertEqual(check['source'], 'scripted')
        self.assertEqual(check['suggested_action_id'], 'follow')
        self.assertNotEqual(check['player_action'], 'garbage')
        self.assertEqual(self.rolls, [])

    def test_authored_question_reveals_the_clue_only_on_successful_crossing(self):
        for die, expected in ((20, True), (1, False)):
            game = self.game(stage=2, die=die)
            state = game.offer_suggestion(request(game, 'question'))
            self.assertFalse(game.secret_revealed)
            self.assertEqual((state['pending_check']['skill'], state['pending_check']['bonus']), ('perception', 2))
            self.confirm(game)
            self.assertEqual(game.secret_revealed, expected)

    def test_raw_chat_cannot_claim_authored_action_or_clue_privileges(self):
        game = self.game(stage=2)
        before = game.public()
        context = game.begin_message(request(game, 'question', text='What is happening?',
                                             kind='check', source='scripted', suggested_action_id='question'))
        self.assertEqual(context['message'], 'What is happening?')
        self.assertIsNone(game.pending_check)
        game.finish_message({'kind': 'reply', 'text': 'You are at the broken bridge.', 'source': 'hermes'})
        self.assertEqual(mechanics(game.public()), mechanics(before))
        self.assertEqual(self.rolls, [])
        game.begin_message(request(game, 'question', text='I call out to distract the guards while crossing.'))
        game.finish_message({'kind': 'check', 'text': 'Roll to distract the guards.', 'source': 'hermes',
                             'skill': 'persuasion', 'difficulty': 'normal', 'goal': 'advance',
                             'label': 'Distract the guards', 'suggested_action_id': 'question'})
        self.assertNotIn('suggested_action_id', game.pending_check)
        self.confirm(game)
        self.assertFalse(game.secret_revealed)

    def test_raw_scripted_reply_still_cannot_offer_a_check(self):
        game = self.game()
        game.begin_message(request(game, 'shield', text='adaasdasd'))
        game.finish_message({'kind': 'check', 'text': 'Roll to raise a shield.', 'source': 'scripted',
                             'skill': 'combat', 'difficulty': 'normal', 'goal': 'advance', 'label': 'Raise a shield'})
        self.assertIsNone(game.pending_check)
        self.assertEqual(self.rolls, [])
        self.assertEqual(game.turn, 0)
        self.assertEqual(game.messages[-1]['kind'], 'clarify')

    def test_next_player_keeps_own_location_choices_after_actor_crosses(self):
        for stage in (0, 3):
            for hero, action_id in [('fighter', 'sword'), ('rogue', 'pick_lock'), ('wizard', 'examine_rune')]:
                with self.subTest(stage=stage, hero=hero):
                    game = Encounter(2, ['Ada', 'Ben'], [hero, hero], roller=lambda: 20)
                    game.turn = stage
                    game.scene = SCENES[stage]
                    for player in game.players:
                        player['journey_stage'] = stage
                    original = next(c for c in game.choices('1') if c['id'] == action_id)
                    game.offer_suggestion(request(game, action_id))
                    context = self.confirm(game)
                    self.assertEqual(game.turn, stage)
                    self.assertEqual(game.current_player_id, '2')
                    self.assertEqual(game.scene, SCENES[stage])
                    self.assertEqual([p['journey_stage'] for p in game.players], [stage + 1, stage])
                    updated = next(c for c in game.choices('2') if c['id'] == action_id)
                    self.assertEqual(updated['prompt'], original['prompt'])
                    self.assertIn('Ada', context['fallback_text'])
                    self.assertNotIn('everyone', context['transition_text'])
                    self.assertEqual(game.public()['action_count'], 1)

    def test_custom_setbacks_explain_blocked_obstacle_and_actor_damage(self):
        blocked_words = [('still-locked gate', 'dart wound'), ('falls back', 'armor patrol'),
                         ('near ledge', 'scrapes'), ('door stays sealed', 'burns')]
        for stage, words in enumerate(blocked_words):
            with self.subTest(stage=stage):
                game = Encounter(2, ['Ada', 'Ben'], ['fighter', 'rogue'], roller=lambda: 1)
                game.turn = stage
                game.scene = SCENES[stage]
                for player in game.players:
                    player['journey_stage'] = stage
                game.begin_message(request(game, None, text='I improvise a careful route.'))
                game.finish_message({'kind': 'check', 'text': 'Roll for your improvised route.',
                                     'source': 'hermes', 'skill': 'survival', 'difficulty': 'normal',
                                     'goal': 'advance', 'label': 'Improvise a careful route'})
                context = self.confirm(game)
                for word in words:
                    self.assertIn(word, context['fallback_text'])
                self.assertTrue(context['fallback_text'].startswith('Ada '))
                self.assertNotIn('HP', context['fallback_text'])
                self.assertLessEqual(len(context['fallback_text'].split()), 22)
                self.assertEqual(game.turn, stage)
                self.assertEqual([p['journey_stage'] for p in game.players], [stage, stage])
                self.assertEqual(game.hp, 3)
                self.assertEqual([p['hp'] for p in game.players], [2, 3])
                self.assertIn('Ada takes a hit', context['transition_text'])
                self.assertIn('obstacle is unresolved', context['transition_text'])
                self.assertNotIn('HP', context['transition_text'])
                self.assertFalse(context['location_advanced'])
                self.assertEqual(game.current_player_id, '2')



if __name__ == '__main__':
    unittest.main()
