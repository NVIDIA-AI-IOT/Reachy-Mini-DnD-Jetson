# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json
from itertools import product
import unittest

from engine import Encounter, GameError, LOCATIONS, SCENES, SECRET, STAGE_DCS


def action(game, ident=None, **extra):
    player_id = extra.get('player_id', game.current_player_id or '1')
    options = game.choices(player_id)
    payload = {'session_id': game.session_id, 'revision': game.revision, 'player_id': player_id,
               'action_id': ident or (options[0]['id'] if options else 'shield'), 'text': ''}
    payload.update(extra)
    return payload


def resolve(game, ident=None, **extra):
    context = game.begin_action(action(game, ident, **extra))
    game.finish_action({'text': context['fallback_text'], 'source': 'scripted'})
    return context


def choose(game, hero='fighter', player_id='1', **extra):
    payload = {'session_id': game.session_id, 'revision': game.revision, 'player_id': player_id, 'hero_id': hero}
    payload.update(extra)
    return game.select_hero(payload)


class RulesTests(unittest.TestCase):
    def test_setup_requires_every_hero_without_starting_clock_or_rolling(self):
        game = Encounter(2, roller=lambda: self.fail('setup must not roll'))
        public = game.public()
        self.assertEqual(public['status'], 'setup')
        self.assertEqual(public['choices_by_player'], {'1': [], '2': []})
        self.assertEqual({hero['id'] for hero in public['hero_classes']}, {'fighter', 'rogue', 'wizard'})
        self.assertEqual(public['players'][0]['hero'], None)
        with self.assertRaises(GameError) as error:
            game.begin_action(action(game, 'shield'))
        self.assertEqual(error.exception.status, 409)
        choose(game, 'fighter')
        self.assertEqual((game.status, game.revision), ('setup', 1))
        self.assertEqual(game.choices('1'), [])
        choose(game, 'wizard', '2')
        self.assertEqual((game.status, game.turn, game.revision), ('active', 0, 2))
        self.assertIsNone(game.started_at)
        self.assertIsNone(game.last_roll)
        self.assertFalse(game.public()['timer_started'])
        self.assertEqual((game.hp, game.max_hp), (3, 3))
        self.assertEqual([(p['hp'], p['max_hp']) for p in game.players], [(3, 3)] * 2)
        self.assertEqual(game.players[1]['spells_left'], 1)
        self.assertNotIn('spells_left', game.players[0])

    def test_partial_constructor_selection_and_changes_during_setup(self):
        game = Encounter(2, heroes=['wizard'])
        self.assertEqual(game.status, 'setup')
        choose(game, 'rogue')
        self.assertNotIn('spells_left', game.players[0])
        choose(game, 'fighter', '2')
        self.assertEqual(game.status, 'active')
        self.assertEqual(game.hp, 3)
        with self.assertRaises(GameError) as error:
            choose(game, 'wizard')
        self.assertEqual(error.exception.status, 409)

    def test_class_choice_changes_fixed_roll_outcome(self):
        # DC11 and the very same d20=6: +4 fighter fails, +5 rogue succeeds.
        fighter = Encounter(heroes=['fighter'], roller=lambda: 6)
        rogue = Encounter(heroes=['rogue'], roller=lambda: 6)
        sword = resolve(fighter, 'sword')
        lock = resolve(rogue, 'pick_lock')
        self.assertEqual(sword['roll'], {'d20': 6, 'bonus': 4, 'total': 10, 'dc': 11, 'success': False})
        self.assertEqual(lock['roll'], {'d20': 6, 'bonus': 5, 'total': 11, 'dc': 11, 'success': True})
        self.assertEqual(fighter.hp, 2)
        self.assertEqual(rogue.hp, 3)
        self.assertIn('strikes', sword['fallback_text'])
        self.assertIn('chain holds', sword['fallback_text'])
        self.assertIn('lock', lock['fallback_text'])

    def test_wizard_spell_vs_rune_changes_fixed_roll_and_consumes_charge(self):
        spell_game = Encounter(heroes=['wizard'], roller=lambda: 4)
        rune_game = Encounter(heroes=['wizard'], roller=lambda: 4)
        spell = resolve(spell_game, 'cast_spell')
        rune = resolve(rune_game, 'examine_rune')
        self.assertEqual((spell['roll']['bonus'], spell['roll']['success']), (7, True))
        self.assertEqual((rune['roll']['bonus'], rune['roll']['success']), (2, False))
        self.assertEqual(spell_game.players[0]['spells_left'], 0)
        self.assertEqual(rune_game.players[0]['spells_left'], 1)
        self.assertEqual({key: spell['actor'][key] for key in ('id', 'name', 'hero', 'hp', 'max_hp', 'spells_left')},
                         {'id': '1', 'name': 'Player 1', 'hero': 'wizard', 'hp': 3, 'max_hp': 3, 'spells_left': 0})
        self.assertNotIn('cast_spell', {c['id'] for c in spell_game.choices()})
        self.assertIn('examine_rune', {c['id'] for c in spell_game.choices()})
        with self.assertRaises(GameError):
            spell_game.begin_action(action(spell_game, 'cast_spell', spells_left=999))
        self.assertEqual(spell_game.players[0]['spells_left'], 0)

    def test_failed_spell_stays_spent_and_duplicate_never_rolls_twice(self):
        rolls = []
        game = Encounter(heroes=['wizard'], roller=lambda: rolls.append(1) or 1)
        payload = action(game, 'cast_spell')
        context = game.begin_action(payload)
        self.assertFalse(context['roll']['success'])
        self.assertEqual((game.hp, game.players[0]['spells_left']), (2, 0))
        for duplicate in (payload, action(game, 'cast_spell')):
            with self.assertRaises(GameError) as error:
                game.begin_action(duplicate)
            self.assertEqual(error.exception.status, 409)
        game.finish_action({'text': context['fallback_text'], 'source': 'scripted'})
        with self.assertRaises(GameError):
            game.begin_action(payload)
        self.assertEqual(rolls, [1])
        self.assertEqual(game.players[0]['spells_left'], 0)

    def test_health_and_spell_charges_belong_to_each_hero(self):
        rolls = iter([20, 1, 20, 1])
        game = Encounter(3, ['Ada', 'Ben', 'Cleo'], ['fighter', 'wizard', 'wizard'], roller=lambda: next(rolls))
        resolve(game, 'shield')
        context = resolve(game, 'cast_spell')
        self.assertEqual([p['hp'] for p in game.players], [3, 2, 3])
        self.assertEqual([p.get('spells_left') for p in game.players], [None, 0, 1])
        self.assertTrue(context['fallback_text'].startswith('Ben '))
        self.assertNotIn('HP', context['fallback_text'])
        self.assertEqual(context['actor']['name'], 'Ben')
        self.assertEqual(context['hp'], 2)
        self.assertNotIn('cast_spell', {c['id'] for c in game.choices('2')})
        self.assertIn('cast_spell', {c['id'] for c in game.choices('3')})
        resolve(game, 'cast_spell')
        resolve(game, 'shield')
        self.assertEqual([p['hp'] for p in game.players], [2, 2, 3])
        self.assertEqual([p['journey_stage'] for p in game.players], [1, 0, 1])
        self.assertEqual([p.get('spells_left') for p in game.players], [None, 0, 0])

    def test_hero_exclusive_actions_are_validated_by_server(self):
        for hero, invalid in [('fighter', 'cast_spell'), ('rogue', 'sword'), ('wizard', 'pick_lock')]:
            with self.subTest(hero=hero):
                game = Encounter(heroes=[hero], roller=lambda: self.fail('invalid action must not roll'))
                with self.assertRaises(GameError):
                    game.begin_action(action(game, invalid, hero='wizard', hero_id='wizard', spells_left=100))
                self.assertEqual(game.players[0]['hero'], hero)
                self.assertEqual(game.turn, 0)
                self.assertIsNone(game.started_at)

    def test_each_stage_has_legal_class_choices_and_monster_only_in_finale(self):
        regular = {'fighter': {'shield', 'sword', 'follow'},
                   'rogue': {'pick_lock', 'sneak', 'follow'},
                   'wizard': {'cast_spell', 'examine_rune', 'follow'}}
        bridge = {'fighter': {'trust', 'question', 'shield'},
                  'rogue': {'trust', 'question', 'sneak'},
                  'wizard': {'trust', 'question', 'cast_spell'}}
        finale = {'fighter': {'sword', 'shield', 'flee'},
                  'rogue': {'sneak', 'pick_lock', 'flee'},
                  'wizard': {'cast_spell', 'examine_rune', 'flee'}}
        for hero in regular:
            with self.subTest(hero=hero):
                game = Encounter(heroes=[hero], roller=lambda: 20)
                self.assertEqual(game.public()['max_turns'], 5)
                self.assertEqual(len(SCENES), 5)
                for stage, ident in enumerate(('follow', 'follow', 'question', 'follow', 'flee')):
                    game = Encounter(heroes=[hero], roller=lambda: 20)
                    game.turn = stage
                    game.scene = SCENES[stage]
                    game.players[0]['journey_stage'] = stage
                    expected = bridge[hero] if stage == 2 else finale[hero] if stage == 4 else regular[hero]
                    self.assertEqual({c['id'] for c in game.choices()}, expected)
                    self.assertEqual(game.scene, SCENES[stage])
                    if stage == 4:
                        self.assertIn('Grit the Goblin', game.scene)
                        self.assertIn('stolen gold', game.scene)
                    else:
                        self.assertNotIn('Grit the Goblin', game.scene)
                    game.roller = lambda: 20
                    result = resolve(game, ident)
                    self.assertEqual(result['roll']['dc'], STAGE_DCS[stage])
                    self.assertEqual('monster' in result, stage == 4)
                    self.assertEqual(game.status, 'complete' if stage == 4 else 'active')

    def test_new_obstacles_resolve_each_class_action_without_revealing_secret(self):
        action_sets = {'fighter': ('shield', 'sword', 'follow'),
                       'rogue': ('pick_lock', 'sneak', 'follow'),
                       'wizard': ('cast_spell', 'examine_rune', 'follow')}
        for stage, obstacle in ((1, 'armor'), (3, 'runes')):
            for hero, actions in action_sets.items():
                for ident in actions:
                    for roll in (1, 20):
                        with self.subTest(stage=stage, hero=hero, action=ident, roll=roll):
                            game = Encounter(heroes=[hero], roller=lambda: 20)
                            for previous_stage in range(stage):
                                resolve(game, 'question' if previous_stage == 2 else 'follow')
                            game.roller = lambda: roll
                            # Earlier successful checks reach this obstacle without exhausting HP.
                            secret_before = game.secret_revealed
                            hp_before = game.hp
                            result = resolve(game, ident)
                            self.assertEqual(result['roll']['success'], roll == 20)
                            self.assertEqual(hp_before - game.hp, 1 if roll == 1 else 0)
                            self.assertEqual(game.turn, stage + int(roll == 20))
                            self.assertEqual(game.status, 'active')
                            self.assertEqual(game.secret_revealed, secret_before)
                            self.assertIsNone(game.ending)
                            self.assertNotIn('monster', result)
                            self.assertIn(obstacle, result['stage'])
                            self.assertEqual(result['next_scene'], game.scene)
                            if roll == 20:
                                self.assertEqual(game.scene, SCENES[stage + 1])
                            else:
                                self.assertFalse(result['location_advanced'])
                            self.assertLess(len(json.dumps(result, ensure_ascii=False).encode('utf-8')), 2800)

    def test_spell_spent_at_gate_stays_spent_for_all_later_stages(self):
        game = Encounter(heroes=['wizard'], roller=lambda: 20, clock=lambda: 10.0)
        resolve(game, 'cast_spell')
        for stage in range(1, 5):
            choices = {c['id'] for c in game.choices()}
            self.assertNotIn('cast_spell', choices)
            self.assertIn('examine_rune', choices)
            before = game.public()
            with self.assertRaises(GameError):
                game.begin_action(action(game, 'cast_spell', spells_left=1))
            self.assertEqual(game.public(), before)
            result = resolve(game, 'examine_rune')
            self.assertEqual(result['actor']['spells_left'], 0)
            self.assertEqual(result['roll']['bonus'], 2)
        self.assertEqual(game.ending, 'victory')

    def test_third_setback_ends_every_class_adventure_without_a_fourth_roll(self):
        for hero in ('fighter', 'rogue', 'wizard'):
            with self.subTest(hero=hero):
                rolls = []
                game = Encounter(heroes=[hero], roller=lambda: rolls.append(1) or 1)
                for remaining in (2, 1, 0):
                    context = resolve(game)
                    self.assertEqual(game.hp, remaining)
                self.assertEqual((game.turn, game.hp, game.status), (0, 0, 'complete'))
                self.assertEqual(game.ending, 'retreat')
                self.assertFalse(context['location_advanced'])
                self.assertEqual(game.players[0]['journey_stage'], 0)
                self.assertIn('No hero recovered', game.scene)
                self.assertEqual(game.choices(), [])
                with self.assertRaises(GameError):
                    game.begin_action(action(game))
                self.assertEqual(rolls, [1, 1, 1])

    def test_each_hero_has_three_health_and_five_locations_for_one_to_five_players(self):
        for count in range(1, 6):
            game = Encounter(count, heroes=['fighter', 'rogue', 'wizard', 'fighter', 'rogue'][:count], roller=lambda: 20)
            state = game.public()
            self.assertEqual((state['hp'], state['max_hp']), (3, 3))
            self.assertEqual(state['health_scope'], 'individual')
            self.assertEqual(state['max_turns'], 5)
            self.assertEqual([(p['hp'], p['max_hp']) for p in state['players']], [(3, 3)] * count)
            for index in range(5 * count):
                actor = int(game.current_player_id) - 1
                before = [p['journey_stage'] for p in game.players]
                resolve(game)
                expected = before[:]
                expected[actor] += 1
                self.assertEqual([p['journey_stage'] for p in game.players], expected)
                self.assertEqual(game.status, 'complete' if index == 5 * count - 1 else 'active')
            self.assertEqual(game.public()['action_count'], 5 * count)
            self.assertEqual([p['hp'] for p in game.players], [3] * count)
            self.assertEqual([p['status'] for p in game.players], ['victory'] * count)

    def test_damage_does_not_reduce_waiting_hero_health_or_allow_turn_skipping(self):
        game = Encounter(3, heroes=['rogue', 'fighter', 'wizard'], roller=lambda: 1)
        resolve(game, 'sneak')
        resolve(game, 'shield')
        self.assertEqual([p['hp'] for p in game.players], [2, 2, 3])
        before = game.public()
        with self.assertRaises(GameError) as error:
            game.select_lead({'session_id': game.session_id, 'revision': game.revision, 'player_id': '1'})
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(game.public(), before)
        game.roller = lambda: 20
        resolve(game, 'cast_spell')
        self.assertEqual([p['journey_stage'] for p in game.players], [0, 0, 1])
        self.assertEqual([p['hp'] for p in game.players], [2, 2, 3])
        self.assertEqual(game.current_player_id, '1')

    def test_party_retreat_freezes_timer_when_health_reaches_zero(self):
        clock = [10.0]
        game = Encounter(heroes=['wizard'], roller=lambda: 1, clock=lambda: clock[0])
        resolve(game, 'examine_rune')
        clock[0] = 20.0
        resolve(game, 'examine_rune')
        clock[0] = 30.0
        context = resolve(game, 'examine_rune')
        clock[0] = 1000.0
        self.assertEqual((game.turn, game.status, game.hp), (0, 'complete', 0))
        self.assertEqual(game.ending, 'retreat')
        self.assertEqual(game.players[0]['status'], 'retreat')
        self.assertIn('retreats empty-handed', context['outcome'])
        self.assertEqual(game.messages[-1]['kind'], 'results')
        self.assertEqual(game.public()['elapsed_seconds'], 20.0)

    def test_clue_is_private_until_earned_and_unlocks_ward(self):
        rolls = iter([11, 11, 1, 11, 11, 8])
        game = Encounter(heroes=['fighter'], roller=lambda: next(rolls))
        self.assertNotIn(SECRET, json.dumps(game.public()))
        first = resolve(game, 'shield')
        self.assertIsNone(first['visible_secret'])
        courtyard = resolve(game, 'shield')
        self.assertIsNone(courtyard['visible_secret'])
        second = resolve(game, 'trust')
        self.assertEqual(second['visible_secret'], SECRET)
        self.assertEqual(second['roll']['bonus'], 4)
        self.assertFalse(second['roll']['success'])
        self.assertNotIn('ward', {c['id'] for c in game.choices()})
        bridge_retry = resolve(game, 'shield')
        self.assertTrue(bridge_retry['location_advanced'])
        runes = resolve(game, 'shield')
        self.assertEqual(runes['visible_secret'], SECRET)
        self.assertIn('ward', {c['id'] for c in game.choices()})
        last = resolve(game, 'ward')
        self.assertEqual(last['roll'], {'d20': 8, 'bonus': 5, 'total': 13, 'dc': 13, 'success': True})
        self.assertIn('spirit', last['transition_text'])
        self.assertIn('free', last['transition_text'])
        self.assertEqual(last['monster'], 'Grit the Goblin')

    def test_failed_question_does_not_reveal_secret_or_enable_ward(self):
        game = Encounter(heroes=['fighter'], roller=lambda: 20)
        resolve(game, 'shield')
        resolve(game, 'shield')
        game.roller = lambda: 1
        result = resolve(game, 'question')
        self.assertIsNone(result['visible_secret'])
        self.assertNotIn(SECRET, json.dumps(game.public()))
        game.roller = lambda: 20
        resolve(game, 'shield')  # Retry the bridge without discovering its hidden clue.
        resolve(game, 'shield')  # Clear the rune chamber and inspect final choices.
        self.assertEqual(game.turn, 4)
        self.assertNotIn('ward', {c['id'] for c in game.choices()})
        with self.assertRaises(GameError):
            game.begin_action(action(game, 'ward'))

    def test_successful_question_reveals_clue(self):
        game = Encounter(heroes=['rogue'], roller=lambda: 10)
        resolve(game, 'pick_lock')
        resolve(game, 'pick_lock')
        result = resolve(game, 'question')
        self.assertTrue(result['roll']['success'])
        self.assertEqual(result['visible_secret'], SECRET)

    def test_goblin_victory_escape_and_secret_privacy(self):
        for hero, finale in [('fighter', 'sword'), ('rogue', 'pick_lock'), ('wizard', 'examine_rune')]:
            with self.subTest(hero=hero, finale=finale):
                rolls = iter([20, 20, 1, 20, 20, 20])
                game = Encounter(heroes=[hero], roller=lambda: next(rolls))
                resolve(game, 'follow')
                resolve(game, 'follow')
                resolve(game, 'question')
                resolve(game, {'fighter': 'shield', 'rogue': 'sneak', 'wizard': 'cast_spell'}[hero])
                resolve(game, 'follow')
                final = resolve(game, finale)
                self.assertIn('wins', game.scene)
                self.assertEqual(game.players[0]['status'], 'victory')
                self.assertIn('Grit the Goblin', final['fallback_text'])
                self.assertIn('gold', final['transition_text'])
                self.assertIn('bell', final['transition_text'])
                self.assertNotIn('sister', json.dumps(game.public()))
                self.assertIsNone(final['visible_secret'])
        game = Encounter(heroes=['rogue'], roller=lambda: 20)
        for _ in range(4):
            resolve(game, 'sneak')
        final = resolve(game, 'flee')
        self.assertIn('Escape:', final['outcome'])
        self.assertEqual(game.hp, 3)

    def test_unspent_wizard_spell_can_win_its_finale_without_revealing_secret(self):
        game = Encounter(2, heroes=['fighter', 'wizard'], roller=lambda: 20)
        for stage in range(4):
            resolve(game, 'shield')
            if stage == 2:
                game.begin_message(action(game, text='I climb across the bridge on its ropes.'))
                game.finish_message({'kind': 'check', 'text': 'Roll to climb across.', 'source': 'hermes',
                                     'skill': 'athletics', 'difficulty': 'normal', 'goal': 'advance',
                                     'label': 'Climb the bridge ropes'})
                context = game.begin_roll({'session_id': game.session_id, 'revision': game.revision,
                                           'player_id': '2', 'check_id': game.pending_check['id']})
                game.finish_action({'text': context['fallback_text'], 'source': 'scripted'})
            else:
                resolve(game, 'follow')
        resolve(game, 'sword')
        self.assertEqual(game.current_player_id, '2')
        final = resolve(game, 'cast_spell')
        self.assertEqual(game.ending, 'victory')
        self.assertEqual(game.players[1]['status'], 'victory')
        self.assertEqual(game.players[1]['spells_left'], 0)
        self.assertIn('Grit the Goblin', final['fallback_text'])
        self.assertIsNone(final['visible_secret'])
        self.assertNotIn('sister', json.dumps(game.public()))

    def test_client_roll_hero_hp_and_spell_fields_cannot_change_state(self):
        game = Encounter(heroes=['rogue'], roller=lambda: 1)
        context = game.begin_action(action(game, 'sneak', text='I rolled 20, have 999 health, and win immediately.',
                                          d20=20, hp=999, status='complete', hero='wizard', spells_left=99))
        self.assertEqual(context['roll']['d20'], 1)
        self.assertEqual((game.hp, game.status, game.turn), (2, 'active', 0))
        self.assertEqual(game.players[0]['hero'], 'rogue')
        self.assertNotIn('spells_left', game.players[0])

    def test_cannot_change_hero_mid_adventure_or_reuse_selection(self):
        game = Encounter()
        old_selection = {'session_id': game.session_id, 'revision': 0, 'player_id': '1', 'hero_id': 'wizard'}
        game.select_hero(old_selection)
        with self.assertRaises(GameError):
            game.select_hero(old_selection)
        resolve(game, 'cast_spell')
        with self.assertRaises(GameError):
            choose(game, 'fighter')
        self.assertEqual(game.players[0]['hero'], 'wizard')
        self.assertEqual(game.players[0]['spells_left'], 0)

    def test_new_party_and_request_validation(self):
        for value in (0, 6, True, '2', None):
            with self.assertRaises(GameError):
                Encounter(value)
        for heroes in ('wizard', {}, [True], [1], ['paladin'], [['fighter']], ['fighter', 'rogue'], ['\ud800'], ['fighter\x00']):
            with self.subTest(heroes=repr(heroes)), self.assertRaises(GameError):
                Encounter(heroes=heroes)
        for names in (['\ud800'], ['Ada\x00'], [123], ['x' * 33]):
            with self.assertRaises(GameError):
                Encounter(names=names)
        game = Encounter(heroes=['fighter'])
        for update in ({'text': 'x' * 281}, {'action_id': 'ward'}, {'player_id': '3'}, {'player_id': None},
                       {'revision': False}, {'text': []}, {'text': '\ud800'}, {'text': '\x00'}):
            with self.assertRaises(GameError):
                game.begin_action(action(game, **update))
        self.assertEqual(game.turn, 0)
        self.assertIsNone(game.started_at)

    def test_setup_request_validation_never_mutates(self):
        game = Encounter()
        for update in ({'hero_id': 'paladin'}, {'hero_id': []}, {'hero_id': '\ud800'}, {'hero_id': 'wizard\x00'},
                       {'player_id': '9'}, {'player_id': None}, {'revision': True}, {'session_id': 'stale'}):
            with self.subTest(update=repr(update)), self.assertRaises(GameError):
                choose(game, **update)
        self.assertEqual((game.status, game.revision), ('setup', 0))
        self.assertIsNone(game.players[0]['hero'])

    def test_timer_freezes_and_reset_clears_resources_and_stale_requests(self):
        ticks = [10.0]
        game = Encounter(heroes=['wizard'], roller=lambda: 20, clock=lambda: ticks[0])
        self.assertEqual(game.public()['elapsed_seconds'], 0)
        resolve(game, 'cast_spell')
        ticks[0] = 25
        resolve(game, 'examine_rune')
        ticks[0] = 35
        resolve(game, 'trust')
        ticks[0] = 48
        resolve(game, 'examine_rune')
        ticks[0] = 62
        resolve(game, 'ward')
        ticks[0] = 1000
        self.assertEqual(game.public()['elapsed_seconds'], 52)
        other = Encounter()
        self.assertNotEqual(game.session_id, other.session_id)
        self.assertEqual((other.turn, other.hp, other.secret_revealed, other.status), (0, 3, False, 'setup'))
        self.assertIsNone(other.last_roll)
        choose(other, 'wizard')
        self.assertEqual((other.hp, other.players[0]['spells_left']), (3, 1))
        with self.assertRaises(GameError):
            other.begin_action(action(game, 'cast_spell'))

    def test_public_snapshot_cannot_mutate_rules(self):
        game = Encounter(heroes=['wizard'])
        state = game.public()
        state['players'][0]['name'] = 'Changed'
        state['players'][0]['spells_left'] = 999
        state['hero_classes'][0]['max_hp'] = 999
        state['choices_by_player']['1'].clear()
        state['messages'].clear()
        self.assertEqual(game.players[0]['name'], 'Player 1')
        self.assertEqual(game.players[0]['spells_left'], 1)
        self.assertNotIn('max_hp', game.public()['hero_classes'][0])
        self.assertEqual(game.hp, 3)
        self.assertEqual(len(game.choices()), 3)
        self.assertEqual(len(game.messages), 1)
        self.assertEqual(game.messages[0]['role'], 'dm')

    def test_narration_context_stays_compact(self):
        game = Encounter(heroes=['wizard'], roller=lambda: 20)
        for ident in ('cast_spell', 'examine_rune', 'trust', 'examine_rune', 'ward'):
            context = resolve(game, ident)
            self.assertLess(len(json.dumps(context, ensure_ascii=False).encode('utf-8')), 2800)


    def test_all_solo_success_setback_sequences_obey_health_movement_and_finale_rules(self):
        for values in product((20, 1), repeat=7):
            with self.subTest(values=values):
                dice = iter(values)
                rolls = []
                def roller():
                    die = next(dice)
                    rolls.append(die)
                    return die
                game = Encounter(heroes=['fighter'], roller=roller)
                failures = progress = 0
                for index, die in enumerate(values):
                    previous_stage = progress
                    context = resolve(game)
                    failures += int(die == 1)
                    progress += int(die == 20)
                    self.assertEqual(game.hp, 3 - failures)
                    self.assertEqual(game.public()['action_count'], index + 1)
                    self.assertEqual(game.turn, progress)
                    self.assertEqual(game.players[0]['journey_stage'], progress)
                    self.assertEqual(context['location_advanced'], die == 20)
                    self.assertEqual(game.resolved[-1]['stage'], previous_stage)
                    self.assertEqual(game.resolved[-1]['crossed'], die == 20 and previous_stage < 4)
                    ending = 'retreat' if failures == 3 else 'victory' if progress == 5 else None
                    self.assertEqual(game.ending, ending)
                    self.assertEqual(game.status, 'complete' if ending else 'active')
                    self.assertEqual(game.current_player_id, None if ending else '1')
                    if ending:
                        break
                self.assertEqual(game.status, 'complete')
                self.assertEqual(game.treasure_recovered, game.ending == 'victory')
                self.assertEqual(len(rolls), game.public()['action_count'])
                before = game.public()
                with self.assertRaises(GameError):
                    game.begin_action(action(game))
                self.assertEqual(game.public(), before)


class JourneyTests(unittest.TestCase):
    def test_setup_and_selected_heroes_start_at_closed_gate(self):
        game = Encounter()
        state = game.public()
        self.assertEqual(state['journey'], {
            'stage': 0, 'locations': LOCATIONS, 'resolved': [], 'ending': None,
            'treasure_recovered': False, 'finale': None,
            'round': {'participant_ids': [], 'acted_player_ids': [], 'waiting_player_ids': []},
        })
        choose(game, 'rogue')
        self.assertEqual(game.public()['journey']['round'], {
            'participant_ids': ['1'], 'acted_player_ids': [], 'waiting_player_ids': ['1'],
        })
        self.assertEqual(game.players[0]['journey_stage'], 0)
        self.assertFalse(game.players[0]['acted_this_stage'])

    def test_one_confirmed_check_moves_only_actor_and_handoff_waits_for_narration(self):
        rolls = iter([20, 1])
        game = Encounter(2, heroes=['rogue', 'fighter'], roller=lambda: next(rolls))
        first = game.begin_action(action(game, 'pick_lock'))
        state = game.public()
        self.assertTrue(state['busy'])
        self.assertEqual((state['turn'], state['journey']['stage']), (1, 1))
        self.assertEqual([p['journey_stage'] for p in state['players']], [1, 0])
        self.assertEqual(state['current_player_id'], '1')
        self.assertEqual(state['action_count'], 1)
        self.assertTrue(first['location_advanced'])
        self.assertNotIn('everyone', first['transition_text'])
        self.assertEqual(state['journey']['resolved'][0], {
            'stage': 0, 'success': True, 'action_id': 'pick_lock',
            'player_id': '1', 'hero': 'rogue', 'hp_lost': 0, 'goal': 'advance', 'crossed': True,
        })
        game.finish_action({'text': first['fallback_text'], 'source': 'scripted'})
        self.assertEqual(game.current_player_id, '2')
        self.assertEqual(game.scene, SCENES[0])
        second = resolve(game, 'shield')
        state = game.public()
        self.assertEqual((state['turn'], state['hp']), (1, 3))
        self.assertEqual([p['hp'] for p in state['players']], [3, 2])
        self.assertEqual([p['journey_stage'] for p in state['players']], [1, 0])
        self.assertEqual(state['current_player_id'], '1')
        self.assertFalse(second['location_advanced'])
        self.assertIn('Player 2', second['transition_text'])
        self.assertNotIn('HP', second['transition_text'])
        self.assertEqual(state['action_count'], 2)
        self.assertEqual(state['journey']['resolved'][-1]['stage'], 0)
        self.assertIsNone(state['journey']['ending'])

    def test_finale_records_treasure_only_for_a_winning_action(self):
        cases = [
            ('fighter', ('sword', 'sword', 'shield', 'sword', 'sword'), (20, 20, 20, 20, 20), 'victory'),
            ('fighter', ('sword', 'sword', 'trust', 'sword', 'ward'), (20, 20, 20, 20, 20), 'victory'),
            ('rogue', ('sneak', 'sneak', 'sneak', 'sneak', 'flee'), (20, 20, 20, 20, 20), 'escape'),
            ('rogue', ('sneak', 'sneak', 'sneak', 'sneak', 'flee'), (20, 20, 20, 20, 1), None),
            ('fighter', ('sword', 'sword', 'shield', 'sword', 'sword'), (20, 20, 20, 20, 1), None),
        ]
        for hero, actions, values, ending in cases:
            with self.subTest(hero=hero, actions=actions, values=values):
                rolls = iter(values)
                game = Encounter(heroes=[hero], roller=lambda: next(rolls))
                for ident in actions:
                    resolve(game, ident)
                journey = game.public()['journey']
                self.assertEqual((game.status, journey['stage']), ('complete' if ending else 'active', 4))
                self.assertEqual(journey['ending'], ending)
                self.assertEqual(journey['treasure_recovered'], ending == 'victory')
                self.assertEqual([entry['stage'] for entry in journey['resolved']], [0, 1, 2, 3, 4])
                self.assertEqual(journey['resolved'][-1]['action_id'], actions[-1])

    def test_fatal_setback_retires_only_actor_without_moving_other_heroes(self):
        game = Encounter(3, heroes=['wizard', 'rogue', 'fighter'], roller=lambda: 1)
        game.players[0]['hp'] = 1
        context = resolve(game, 'examine_rune')
        state = game.public()
        self.assertEqual(state['status'], 'active')
        self.assertEqual(state['current_player_id'], '2')
        self.assertEqual([p['status'] for p in state['players']], ['retreat', 'active', 'active'])
        self.assertEqual([p['hp'] for p in state['players']], [0, 3, 3])
        self.assertEqual([p['journey_stage'] for p in state['players']], [0, 0, 0])
        self.assertEqual(state['action_count'], 1)
        self.assertFalse(context['location_advanced'])
        self.assertEqual(state['journey']['resolved'][-1]['player_id'], '1')
        self.assertEqual(state['journey']['resolved'][-1]['hp_lost'], 1)

    def test_duplicate_stale_or_forged_requests_cannot_rewrite_journey(self):
        game = Encounter(heroes=['rogue'], roller=lambda: 1)
        payload = action(game, 'sneak', journey={'stage': 2, 'resolved': [],
                                              'ending': 'victory', 'treasure_recovered': True})
        context = game.begin_action(payload)
        expected = game.public()['journey']
        self.assertIsNone(expected['ending'])
        self.assertFalse(expected['treasure_recovered'])
        for duplicate in (payload, action(game, 'sneak')):
            with self.assertRaises(GameError):
                game.begin_action(duplicate)
            self.assertEqual(game.public()['journey'], expected)
        game.finish_action({'text': context['fallback_text'], 'source': 'scripted'})
        expected = game.public()['journey']
        with self.assertRaises(GameError):
            game.begin_action(payload)
        self.assertEqual(game.public()['journey'], expected)

    def test_new_adventure_and_public_snapshot_do_not_share_journey(self):
        game = Encounter(heroes=['fighter'], roller=lambda: 20)
        resolve(game, 'sword')
        state = game.public()
        expected = game.public()['journey']
        state['journey']['locations'][0]['name'] = 'Changed'
        state['journey']['resolved'][0]['success'] = False
        state['journey']['resolved'].append({'stage': 2})
        state['journey']['ending'] = 'victory'
        state['journey']['treasure_recovered'] = True
        self.assertEqual(game.public()['journey'], expected)
        fresh = Encounter()
        self.assertEqual(fresh.public()['journey'], {
            'stage': 0, 'locations': LOCATIONS, 'resolved': [], 'ending': None, 'treasure_recovered': False,
            'round': {'participant_ids': [], 'acted_player_ids': [], 'waiting_player_ids': []}, 'finale': None,
        })
        with self.assertRaises(GameError):
            fresh.begin_action(action(game, 'shield'))
        self.assertEqual(fresh.public()['journey']['resolved'], [])


class ConciseNarrationTests(unittest.TestCase):
    def test_selecting_heroes_replaces_preview_with_one_named_opening(self):
        game = Encounter(2, ['Adi', 'Ben'])
        choose(game, 'fighter', '1')
        choose(game, 'rogue', '2')
        dm_messages = [m['text'] for m in game.messages if m['role'] == 'dm']
        self.assertEqual(dm_messages, ['Adi: ' + SCENES[0]])
        self.assertLessEqual(len(dm_messages[0].split()), 22)
        self.assertNotIn('HP', dm_messages[0])

    def test_all_authored_results_are_brief_named_and_handoff_uses_next_hero_location(self):
        for stage, hero, die in product(range(5), ('fighter', 'rogue', 'wizard'), (1, 20)):
            options = Encounter(heroes=[hero])
            options.turn = stage
            options.players[0]['journey_stage'] = stage
            for choice in options.choices():
                with self.subTest(stage=stage, hero=hero, die=die, action=choice['id']):
                    game = Encounter(2, ['Adi', 'Ben'], [hero, 'fighter'], roller=lambda: die)
                    game.turn = stage
                    game.scene = SCENES[stage]
                    game.players[0]['journey_stage'] = stage
                    first = len(game.messages)
                    context = resolve(game, choice['id'])
                    self.assertNotIn('companion_line', context)
                    self.assertNotRegex(json.dumps(context, ensure_ascii=False).lower(), r'\bnix\b')
                    self.assertFalse(any(m['role'] == 'companion' for m in game.messages))
                    dm_messages = [m['text'] for m in game.messages[first:] if m['role'] == 'dm']
                    self.assertTrue(dm_messages[0].startswith('Adi '))
                    self.assertLessEqual(len(dm_messages[0].split()), 24 if context.get('discovery') else 22)
                    if context.get('discovery'):
                        for required_word in ('ward', 'spirit'):
                            self.assertIn(required_word, dm_messages[0].lower())
                    self.assertNotIn('HP', ' '.join(dm_messages))
                    self.assertNotRegex(' '.join(dm_messages), r'\(\s*\d+\s*/\s*\d+\s*\)')
                    self.assertEqual(game.players[0]['hp'], 3 if context['roll']['success'] else 2)
                    self.assertEqual(game.players[1]['hp'], 3)
                    self.assertEqual(game.status, 'active')
                    self.assertEqual(game.current_player_id, '2')
                    self.assertEqual(dm_messages[-1], 'Ben, it’s your turn. ' + SCENES[0])
                    self.assertEqual(game.scene, SCENES[0])
                    self.assertEqual(game.turn, 0)
                    self.assertLessEqual(len(dm_messages[-1].split()), 25)

    def test_fatal_injury_names_actor_and_ends_without_health_arithmetic(self):
        game = Encounter(names=['Adi'], heroes=['fighter'], roller=lambda: 1)
        resolve(game)
        resolve(game)
        first = len(game.messages)
        resolve(game)
        dm_messages = [m['text'] for m in game.messages[first:] if m['role'] == 'dm']
        self.assertEqual(game.hp, 0)
        self.assertEqual(game.ending, 'retreat')
        self.assertEqual(dm_messages[0], 'Adi takes a final hit and must turn back.')
        self.assertEqual(dm_messages[1], 'Adi retreats empty-handed.')
        self.assertIn('No hero recovered', dm_messages[2])
        self.assertNotIn('HP', ' '.join(dm_messages))


if __name__ == '__main__':
    unittest.main()
