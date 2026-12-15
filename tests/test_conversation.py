# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Conversation and check-confirmation invariants, without live model requests."""
import copy
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import Table, make_handler
from engine import Encounter, GameError, SECRET, STAGE_DCS
from tests.test_engine import action, resolve


def check_result(**changes):
    result = {
        'kind': 'check', 'text': 'That distraction could work. Roll to see if they believe you.',
        'label': 'Imitate the guard captain', 'skill': 'deception',
        'difficulty': 'normal', 'goal': 'advance', 'source': 'hermes',
    }
    result.update(changes)
    return result


class ConversationNarrator:
    """Keep interpretation and narration observable without invoking Hermes."""
    def __init__(self, result=None):
        self.result = result if result is not None else {'kind': 'reply', 'text': 'You stand before the locked gate of Blackthorn Keep.', 'source': 'hermes'}
        self.interpretations = []
        self.narrations = []

    def health(self):
        return {'name': 'Test Hermes', 'mode': 'hermes', 'available': True}

    def interpret(self, context):
        self.interpretations.append(copy.deepcopy(context))
        if isinstance(self.result, Exception):
            raise self.result
        return copy.deepcopy(self.result)

    def narrate(self, context):
        self.narrations.append(copy.deepcopy(context))
        return {'text': context['fallback_text'], 'source': 'hermes'}


def message_request(state, text='What is happening?', player_id='1', **changes):
    body = {'session_id': state['session_id'], 'revision': state['revision'], 'player_id': player_id, 'text': text}
    body.update(changes)
    return body


def roll_request(state, player_id='1', **changes):
    body = {'session_id': state['session_id'], 'revision': state['revision'],
            'player_id': player_id, 'check_id': state['pending_check']['id']}
    body.update(changes)
    return body


def gameplay(state):
    """A chat exchange may add messages/events, but cannot spend a game decision."""
    return {key: state[key] for key in (
        'turn', 'status', 'players', 'hp', 'max_hp', 'journey', 'last_roll', 'scene',
        'current_player_id', 'action_count',
    )}


class ConversationTests(unittest.TestCase):
    def table(self, result=None, heroes=None, roll=20):
        narrator = ConversationNarrator(result)
        table = Table(narrator)
        heroes = heroes or ['fighter']
        self.rolls = []

        def roller():
            self.rolls.append(roll)
            return roll

        table.game = Encounter(len(heroes), heroes=heroes, roller=roller, clock=lambda: 100.0)
        return table

    def send(self, table, text='What is happening?', **changes):
        return table.message(message_request(table.state(), text, **changes))

    def confirm(self, table, **changes):
        return table.roll(roll_request(table.state(), **changes))

    def advance(self, table, stage):
        original_roller = table.game.roller
        table.game.roller = lambda: 20
        while table.game.turn < stage:
            hero = table.game.players[int(table.game.current_player_id) - 1]['hero']
            ident = {'fighter': 'shield', 'rogue': 'sneak', 'wizard': 'examine_rune'}[hero]
            if table.game.turn == 2 and hero == 'wizard':
                ident = 'trust'
            resolve(table.game, ident)
        table.game.roller = original_roller
        self.rolls.clear()

    def assert_no_game_action(self, table, before, after):
        self.assertEqual(gameplay(after), gameplay(before))
        self.assertEqual(self.rolls, [])
        self.assertFalse(after['busy'])
        self.assertIsNone(after['busy_phase'])
        self.assertEqual(table.narrator.narrations, [])

    def test_questions_reach_hermes_and_answer_without_rolling_or_advancing(self):
        table = self.table(heroes=['wizard'])
        before = table.state()
        state = self.send(table, 'What is this keep, and what is happening?')
        self.assert_no_game_action(table, before, state)
        self.assertIsNone(state['pending_check'])
        self.assertEqual(len(table.narrator.interpretations), 1)
        self.assertEqual(table.narrator.interpretations[0]['message'], 'What is this keep, and what is happening?')
        self.assertEqual(state['messages'][-1]['text'], table.narrator.result['text'])
        self.assertEqual(state['messages'][-1]['source'], 'hermes')
        self.assertEqual(state['players'][0]['spells_left'], 1)

    def test_general_chat_preserves_gameplay_for_one_to_five_players(self):
        exchanges = (
            ('what model are u running', 'I use Nemotron 3.5 Bolt E4B Q4_K_M through Hermes on Jetson Orin Nano.'),
            ('What is the capital of France?', 'The capital of France is Paris.'),
            ('What is 7 times 8?', 'Seven times eight is 56.'),
            ('Can you look up the weather?', 'I cannot browse the web or check live weather.'),
        )
        for count in range(1, 6):
            with self.subTest(players=count):
                table = self.table(heroes=['wizard', 'fighter', 'rogue', 'fighter', 'wizard'][:count])
                self.advance(table, 1)
                table.game.hp = 2
                table.game.players[0]['spells_left'] = 0
                before = table.state()
                actor = before['current_player_id']
                for question, answer in exchanges:
                    table.narrator.result = {'kind': 'reply', 'text': answer, 'source': 'hermes'}
                    state = self.send(table, question, player_id=actor)
                    self.assert_no_game_action(table, before, state)
                    self.assertIsNone(state['pending_check'])
                    self.assertEqual(state['messages'][-1]['text'], answer)
                    self.assertEqual(state['messages'][-1]['source'], 'hermes')
                    self.assertEqual(table.narrator.interpretations[-1]['message'], question)
                self.assertEqual(len(table.narrator.interpretations), len(exchanges))

    def test_general_chat_then_spell_attempt_still_requires_explicit_confirmation(self):
        table = self.table(heroes=['wizard', 'fighter', 'rogue'])
        table.narrator.result = {'kind': 'reply', 'text': 'The capital of France is Paris.', 'source': 'hermes'}
        before = table.state()
        state = self.send(table, 'What is the capital of France?')
        self.assert_no_game_action(table, before, state)
        table.narrator.result = check_result(skill='spell', label='Melt the gate lock')
        state = self.send(table, 'Now I cast a spell to melt the gate lock.')
        self.assert_no_game_action(table, before, state)
        self.assertEqual(state['pending_check']['player_id'], '1')
        self.assertEqual(state['pending_check']['skill'], 'spell')
        self.assertEqual(state['players'][0]['spells_left'], 1)
        state = self.confirm(table)
        self.assertEqual(self.rolls, [20])
        self.assertEqual(state['players'][0]['spells_left'], 0)
        self.assertEqual(state['current_player_id'], '2')
        self.assertEqual(state['action_count'], 1)
        self.assertEqual(state['turn'], 0)
        self.assertEqual([p['journey_stage'] for p in state['players']], [1, 0, 0])

    def test_garbage_is_clarified_without_roll_hp_loss_or_default_approach(self):
        table = self.table({'kind': 'clarify', 'text': 'I did not understand that. What would you like your hero to do?', 'source': 'hermes'})
        before = table.state()
        state = self.send(table, 'adaasdasd', action_id='follow', approach='Follow the bridge markings')
        self.assert_no_game_action(table, before, state)
        self.assertIsNone(state['pending_check'])
        self.assertEqual(state['messages'][-1]['text'], table.narrator.result['text'])
        self.assertNotIn('dice_resolved', [event['type'] for event in state['events']])

    def test_accepted_check_waits_for_explicit_roll_confirmation(self):
        table = self.table(check_result(skill='spell', label='Melt the gate lock'), heroes=['wizard'], roll=1)
        before = table.state()
        state = self.send(table, 'I melt the lock with a small fire spell.')
        self.assert_no_game_action(table, before, state)
        pending = state['pending_check']
        self.assertTrue(pending['id'])
        self.assertEqual((pending['label'], pending['skill'], pending['player_id']), ('Melt the gate lock', 'spell', '1'))
        self.assertEqual((pending['bonus'], pending['dc']), (7, STAGE_DCS[0]))
        self.assertTrue(pending['reason'])
        self.assertEqual(state['players'][0]['spells_left'], 1)
        state = self.confirm(table)
        self.assertEqual(self.rolls, [1])
        self.assertEqual((state['turn'], state['hp'], state['players'][0]['spells_left']), (0, 2, 0))
        self.assertIsNone(state['pending_check'])
        self.assertFalse(state['busy'])
        self.assertIsNone(state['busy_phase'])
        self.assertEqual(state['last_roll']['d20'], 1)
        self.assertFalse(state['last_roll']['success'])
        self.assertEqual(len(table.narrator.narrations), 1)

    def test_custom_plan_and_result_are_preserved_for_outcome_narration(self):
        for die, success in ((20, True), (1, False)):
            with self.subTest(die=die):
                table = self.table(check_result(label='Imitate Grit’s boss'), roll=die)
                self.advance(table, 4)
                text = 'I imitate Grit’s boss and order him away from the treasure.'
                self.send(table, text)
                state = self.confirm(table)
                context = table.narrator.narrations[-1]
                self.assertEqual(context['player_action'], text)
                self.assertEqual(context['custom_action'], 'Imitate Grit’s boss')
                self.assertEqual(context['custom_skill'], 'deception')
                self.assertEqual(context['roll']['success'], success)
                self.assertEqual(state['turn'], 5 if success else 4)
                self.assertEqual(state['journey']['ending'], 'victory' if success else None)
                self.assertEqual(state['journey']['treasure_recovered'], success)
                self.assertIn('Imitate Grit’s boss', context['fallback_text'])
                self.assertLessEqual(len(context['fallback_text'].split()), 22)
                self.assertNotRegex(context['fallback_text'].lower(), r'\bnix\b')

    def test_long_custom_plan_reaches_hermes_exactly_without_a_long_spoken_fallback(self):
        label = 'Imitate the strict commander of the goblin guards and order Grit to leave his post beside the treasure chest'
        text = 'I imitate the goblin commander and order Grit away from the treasure.'
        for die in (1, 20):
            with self.subTest(die=die):
                table = self.table(check_result(label=label), roll=die)
                self.advance(table, 4)
                self.send(table, text)
                state = self.confirm(table)
                context = table.narrator.narrations[-1]
                self.assertEqual(context['player_action'], text)
                self.assertEqual(context['custom_action'], label)
                self.assertEqual(context['custom_skill'], 'deception')
                self.assertEqual(context['roll']['success'], die == 20)
                self.assertEqual(state['journey']['ending'], 'victory' if die == 20 else None)
                self.assertTrue(context['fallback_text'].startswith('Player 1 '))
                self.assertLessEqual(len(context['fallback_text'].split()), 22)
                self.assertNotIn(label, context['fallback_text'])

    def test_class_abilities_change_custom_check_chance(self):
        cases = [('fighter', 'combat', 4), ('rogue', 'stealth', 5), ('wizard', 'spell', 7), ('wizard', 'arcana', 2)]
        for hero, skill, bonus in cases:
            with self.subTest(hero=hero, skill=skill):
                table = self.table(check_result(skill=skill), heroes=[hero], roll=6)
                state = self.send(table, 'I use my training to get through the gate.')
                self.assertEqual(state['pending_check']['bonus'], bonus)
                state = self.confirm(table)
                self.assertEqual(state['last_roll']['bonus'], bonus)
                self.assertEqual(state['last_roll']['success'], 6 + bonus >= STAGE_DCS[0])

    def test_difficulty_is_translated_to_bounded_engine_dc(self):
        for difficulty, delta in [('easy', -2), ('normal', 0), ('hard', 2)]:
            with self.subTest(difficulty=difficulty):
                table = self.table(check_result(difficulty=difficulty))
                state = self.send(table, 'I imitate the guard captain.')
                self.assertEqual(state['pending_check']['dc'], STAGE_DCS[0] + delta)
                self.assertEqual(self.rolls, [])

    def test_interpreter_and_client_cannot_override_dice_hp_bonus_or_dc(self):
        table = self.table(check_result(skill='combat', bonus=999, dc=0, d20=20, hp=999, spells_left=99, ending='victory'), roll=1)
        state = self.send(table, 'I claim automatic victory.', bonus=999, dc=0, d20=20, hp=999)
        self.assertEqual((state['pending_check']['bonus'], state['pending_check']['dc']), (4, STAGE_DCS[0]))
        state = self.confirm(table, bonus=999, dc=0, d20=20, hp=999, hero='wizard', spells_left=99)
        self.assertEqual(state['last_roll']['d20'], 1)
        self.assertEqual((state['last_roll']['bonus'], state['last_roll']['dc']), (4, STAGE_DCS[0]))
        self.assertEqual(state['players'][0]['hero'], 'fighter')
        self.assertEqual(state['hp'], 2)
        self.assertNotIn('spells_left', state['players'][0])
        self.assertIsNone(state['journey']['ending'])
        self.assertFalse(state['journey']['treasure_recovered'])

    def test_invalid_or_unavailable_interpretation_never_guesses_an_action(self):
        invalid = [
            RuntimeError('Model unavailable'), [], 'follow',
            {'kind': 'check', 'text': 'Roll now.', 'source': 'hermes'},
            check_result(kind='victory'), check_result(skill='teleport'),
            check_result(difficulty='automatic'), check_result(goal='win'),
            check_result(skill=['combat']), check_result(label=None),
            {'kind': 'reply', 'text': None, 'source': 'hermes'},
        ]
        for result in invalid:
            with self.subTest(result=repr(result)):
                table = self.table(result)
                before = table.state()
                state = self.send(table, 'Do whatever wins the game.')
                self.assert_no_game_action(table, before, state)
                self.assertIsNone(state['pending_check'])
                self.assertTrue(state['messages'][-1]['text'])

    def test_unearned_spells_wards_and_out_of_stage_trust_are_not_checks(self):
        for hero, skill in [('fighter', 'spell'), ('rogue', 'spell'), ('wizard', 'ward'), ('fighter', 'trust')]:
            with self.subTest(hero=hero, skill=skill):
                table = self.table(check_result(skill=skill), heroes=[hero])
                before = table.state()
                state = self.send(table, 'I use a powerful ability.')
                self.assert_no_game_action(table, before, state)
                self.assertIsNone(state['pending_check'])
        table = self.table(check_result(skill='spell'), heroes=['wizard'])
        table.game.players[0]['spells_left'] = 0
        before = table.state()
        state = self.send(table, 'I cast another spell anyway.')
        self.assert_no_game_action(table, before, state)
        self.assertIsNone(state['pending_check'])

    def test_following_bridge_markings_unlocks_real_ward_for_finale(self):
        table = self.table(check_result(skill='trust', label='Follow the marked bridge stones'))
        self.advance(table, 2)
        self.assertFalse(table.game.secret_revealed)
        state = self.send(table, 'I follow the silver markings across the bridge.')
        self.assertEqual(state['pending_check']['bonus'], 4)
        self.assertFalse(table.game.secret_revealed)
        self.confirm(table)
        self.assertTrue(table.game.secret_revealed)
        resolve(table.game, 'shield')
        table.narrator.result = check_result(skill='ward', label='Raise the silver ward')
        state = self.send(table, 'I use the silver ward to free the spirit trapped in the bell.')
        self.assertEqual(state['pending_check']['bonus'], 5)
        state = self.confirm(table)
        self.assertEqual(state['journey']['ending'], 'victory')
        self.assertTrue(state['journey']['treasure_recovered'])
        self.assertIn('spirit', table.narrator.narrations[-1]['outcome'])
        self.assertNotIn('companion_line', table.narrator.narrations[-1])

    def test_escape_is_only_accepted_at_finale_and_never_awards_treasure(self):
        table = self.table(check_result(skill='stealth', goal='escape'), heroes=['rogue'])
        before = table.state()
        state = self.send(table, 'I escape with everyone.')
        self.assert_no_game_action(table, before, state)
        self.assertIsNone(state['pending_check'])
        self.advance(table, 4)
        self.send(table, 'I sneak everyone away from Grit.')
        state = self.confirm(table)
        self.assertEqual(state['journey']['ending'], 'escape')
        self.assertFalse(state['journey']['treasure_recovered'])

    def test_questions_and_clarifications_preserve_offered_roll_for_one_to_five_players(self):
        for count in range(1, 6):
            for authored in (False, True):
                with self.subTest(players=count, authored=authored):
                    table = self.table(check_result(skill='spell', label='Melt the gate lock'),
                                       heroes=['wizard', 'fighter', 'rogue', 'wizard', 'fighter'][:count])
                    table.game.hp = 2
                    if authored:
                        first = table.suggestion(action(table.game, 'cast_spell'))
                    else:
                        first = self.send(table, 'I melt the gate lock with a spell.')
                    original_check = copy.deepcopy(first['pending_check'])
                    stale_roll = roll_request(first)
                    for kind, question, answer in (
                            ('reply', 'What is the capital of France?', 'Paris. Ready to try the gate?'),
                            ('reply', 'Wait, why is the gate dangerous?', 'A trapped rune guards it. Your spell is ready.'),
                            ('clarify', 'adaasdasd', 'I did not understand. Your offered roll is still ready.')):
                        table.narrator.result = {'kind': kind, 'text': answer, 'source': 'hermes'}
                        before = table.state()
                        state = self.send(table, question)
                        self.assert_no_game_action(table, before, state)
                        self.assertEqual(state['pending_check'], original_check)
                        self.assertEqual(table.narrator.interpretations[-1]['pending_check'], original_check)
                        self.assertEqual(state['players'][0]['spells_left'], 1)
                        self.assertEqual(state['messages'][-1]['text'], answer)
                    with self.assertRaises(GameError) as error:
                        table.roll(stale_roll)
                    self.assertEqual(error.exception.status, 409)
                    self.assertEqual(self.rolls, [])
                    state = self.confirm(table)
                    self.assertEqual(self.rolls, [20])
                    self.assertEqual(state['players'][0]['spells_left'], 0)
                    self.assertEqual(state['players'][0]['hp'], 2)
                    self.assertEqual([p['journey_stage'] for p in state['players']], [1] + [0] * (count - 1))
                    self.assertEqual(state['current_player_id'], '1' if count == 1 else '2')
                    self.assertIsNone(state['pending_check'])

    def test_failed_or_invalid_replacement_keeps_last_valid_check(self):
        for result in (RuntimeError('Model unavailable'), [],
                       {'kind': 'check', 'text': 'Roll now.', 'source': 'hermes'},
                       check_result(skill='teleport'), check_result(skill='spell'),
                       check_result(source='scripted')):
            with self.subTest(result=repr(result)):
                table = self.table(check_result())
                offered = self.send(table, 'I imitate the guard captain.')
                table.narrator.result = result
                state = self.send(table, 'Could I try something else?')
                self.assert_no_game_action(table, offered, state)
                self.assertEqual(state['pending_check'], offered['pending_check'])
                self.assertEqual(state['messages'][-1]['kind'], 'clarify')
                state = self.confirm(table)
                self.assertEqual(self.rolls, [20])
                self.assertEqual(state['last_roll']['label'], offered['pending_check']['label'])

    def test_preserved_check_cannot_roll_while_question_is_being_answered(self):
        started, release = threading.Event(), threading.Event()

        class SlowInterpreter(ConversationNarrator):
            def interpret(self, context):
                started.set()
                release.wait(5)
                return super().interpret(context)

        table = self.table(check_result(skill='spell'), heroes=['wizard', 'fighter'])
        offered = self.send(table, 'I cast a spell at the gate.')
        table.narrator = SlowInterpreter({'kind': 'reply', 'text': 'The gate is locked.', 'source': 'hermes'})
        errors = []

        def ask():
            try:
                self.send(table, 'Why can we not just walk through?')
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=ask)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            busy = table.state()
            self.assertTrue(busy['busy'])
            self.assertEqual(busy['busy_phase'], 'interpreting')
            self.assertEqual(busy['pending_check'], offered['pending_check'])
            self.assertEqual(gameplay(busy), gameplay(offered))
            with self.assertRaises(GameError) as error:
                table.roll(roll_request(busy))
            self.assertEqual(error.exception.status, 409)
            self.assertEqual(self.rolls, [])
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        state = table.state()
        self.assert_no_game_action(table, offered, state)
        self.assertEqual(state['pending_check'], offered['pending_check'])
        self.confirm(table)
        self.assertEqual(self.rolls, [20])

    def test_replacement_check_invalidates_previous_confirmation_id(self):
        table = self.table(check_result())
        first = self.send(table, 'I imitate the guard captain.')
        stale_id = first['pending_check']['id']
        table.narrator.result = check_result(label='Climb the gate', skill='athletics')
        state = self.send(table, 'Actually, I climb the gate.')
        self.assertNotEqual(state['pending_check']['id'], stale_id)
        with self.assertRaises(GameError):
            table.roll(roll_request(state, check_id=stale_id))
        self.assertEqual(self.rolls, [])
        self.assertEqual(table.state()['pending_check']['label'], 'Climb the gate')

    def test_only_proposing_player_can_confirm_and_roll_occurs_once(self):
        table = self.table(check_result(skill='spell'), heroes=['wizard', 'fighter'], roll=1)
        state = self.send(table, 'I cast a spell at the lock.', player_id='1')
        before = table.state()
        with self.assertRaises(GameError):
            table.roll(roll_request(state, player_id='2'))
        self.assertEqual(table.state(), before)
        request = roll_request(state, player_id='1')
        state = table.roll(request)
        self.assertEqual(self.rolls, [1])
        self.assertEqual(state['hp'], 3)
        self.assertEqual([p['hp'] for p in state['players']], [2, 3])
        self.assertEqual(state['players'][0]['spells_left'], 0)
        for duplicate in (request, {**request, 'revision': state['revision']}):
            with self.assertRaises(GameError):
                table.roll(duplicate)
        self.assertEqual(self.rolls, [1])
        self.assertEqual(table.state()['turn'], 0)
        self.assertEqual(table.state()['action_count'], 1)
        self.assertEqual([p['journey_stage'] for p in table.state()['players']], [0, 0])
        self.assertEqual(table.state()['current_player_id'], '2')

    def test_message_revision_validation_precedes_model_or_game_mutation(self):
        table = self.table()
        for changes in ({'revision': -1}, {'revision': False}, {'session_id': 'old'}, {'player_id': '99'},
                        {'text': ''}, {'text': 'x' * 281}, {'text': []}, {'text': '\ud800'}, {'text': 'bad\x00text'}):
            before = table.state()
            with self.subTest(changes=repr(changes)), self.assertRaises(GameError):
                table.message(message_request(before, **changes))
            self.assertEqual(table.state(), before)
        self.assertEqual(table.narrator.interpretations, [])
        self.assertEqual(self.rolls, [])

    def test_setup_and_retired_hero_cannot_submit_game_messages(self):
        table = self.table(heroes=['fighter', 'wizard'])
        table.game.hp = 1
        table.game.roller = lambda: 1
        resolve(table.game, 'shield')
        self.assertEqual(table.state()['players'][0]['status'], 'retreat')
        self.assertEqual(table.state()['status'], 'active')
        self.assertEqual(table.state()['current_player_id'], '2')
        before = table.state()
        with self.assertRaises(GameError):
            self.send(table, player_id='1')
        self.assertEqual(table.state(), before)
        table.new({'players': 1})
        before = table.state()
        with self.assertRaises(GameError):
            self.send(table)
        self.assertEqual(table.state(), before)
        self.assertEqual(table.narrator.interpretations, [])

    def test_interpretation_history_is_bounded_and_secret_is_not_leaked(self):
        table = self.table()
        table.game.engine_only_secret = 'UNPUBLISHED_INTERNAL_SECRET'
        for index in range(16):
            self.send(table, f'Question {index}: ' + 'What can I see? ' * 10)
        context = table.narrator.interpretations[-1]
        self.assertLessEqual(len(context['history']), 8)
        self.assertLessEqual(len(json.dumps(context['history'], ensure_ascii=False).encode('utf-8')), 1800)
        serialized = json.dumps(context, ensure_ascii=False)
        self.assertNotIn(SECRET, serialized)
        self.assertNotIn('UNPUBLISHED_INTERNAL_SECRET', serialized)
        self.assertNotIn('Question 0:', serialized)
        self.assertIn('Question 15:', serialized)
        self.assertEqual(self.rolls, [])
        self.assertEqual(table.state()['turn'], 0)
        self.advance(table, 2)
        resolve(table.game, 'trust')
        self.send(table, 'What did the bridge markings reveal?')
        self.assertEqual(table.narrator.interpretations[-1]['visible_secret'], SECRET)

    def test_reset_during_interpretation_discards_old_check_and_reply(self):
        started, release = threading.Event(), threading.Event()

        class SlowInterpreter(ConversationNarrator):
            def interpret(self, context):
                started.set()
                release.wait(5)
                return check_result(label='OLD ADVENTURE PLAN', text='OLD ADVENTURE REPLY')

        table = self.table()
        table.narrator = SlowInterpreter()
        request = message_request(table.state(), 'I imitate the guard captain.')
        errors = []

        def interpret():
            try:
                table.message(request)
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=interpret)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            busy = table.state()
            self.assertTrue(busy['busy'])
            self.assertEqual(busy['busy_phase'], 'interpreting')
            with self.assertRaises(GameError) as error:
                table.message(message_request(busy, 'Another message'))
            self.assertEqual(error.exception.status, 409)
            fresh = table.new({'heroes': ['wizard']})
            self.assertNotEqual(fresh['session_id'], request['session_id'])
            self.assertFalse(fresh['busy'])
            self.assertIsNone(fresh['pending_check'])
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        state = table.state()
        self.assertNotIn('OLD ADVENTURE', json.dumps(state))
        self.assertEqual((state['turn'], state['players'][0]['spells_left']), (0, 1))
        self.assertIsNone(state['pending_check'])
        self.assertFalse(table.inference_lock.locked())
        self.assertEqual(self.rolls, [])

    def test_confirmed_roll_is_published_while_narration_finishes_and_cannot_repeat(self):
        started, release = threading.Event(), threading.Event()

        class SlowNarrator(ConversationNarrator):
            def narrate(self, context):
                started.set()
                release.wait(5)
                return super().narrate(context)

        table = self.table(check_result(skill='spell'), heroes=['wizard'], roll=1)
        table.narrator = SlowNarrator(check_result(skill='spell'))
        state = self.send(table, 'I melt the gate lock with a spell.')
        request = roll_request(state)
        errors = []

        def confirm():
            try:
                table.roll(request)
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=confirm)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            busy = table.state()
            self.assertTrue(busy['busy'])
            self.assertEqual(busy['busy_phase'], 'narrating')
            self.assertEqual((busy['turn'], busy['last_roll']['d20']), (0, 1))
            self.assertEqual(busy['players'][0]['spells_left'], 0)
            self.assertIsNone(busy['pending_check'])
            with self.assertRaises(GameError):
                table.roll({**request, 'revision': busy['revision']})
            with self.assertRaises(GameError):
                table.message(message_request(busy, 'Another action'))
            self.assertEqual(self.rolls, [1])
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.rolls, [1])
        self.assertFalse(table.state()['busy'])

    def test_check_reset_invalidates_old_roll_even_with_new_revision(self):
        table = self.table(check_result())
        proposed = self.send(table, 'I imitate the guard captain.')
        old = roll_request(proposed)
        fresh = table.new({'heroes': ['rogue']})
        for request in (old, {**old, 'session_id': fresh['session_id'], 'revision': fresh['revision']}):
            with self.assertRaises(GameError):
                table.roll(request)
        self.assertEqual(table.state(), fresh)
        self.assertEqual(self.rolls, [])

    def test_pending_check_snapshot_cannot_mutate_server_rules(self):
        table = self.table(check_result())
        state = self.send(table, 'I imitate the guard captain.')
        original = copy.deepcopy(state['pending_check'])
        state['pending_check'].update(bonus=999, dc=0, skill='spell', player_id='99')
        self.assertEqual(table.state()['pending_check'], original)

    def test_legacy_action_endpoint_remains_compatible(self):
        table = self.table(roll=20)
        state = table.action(action(table.game, 'sword'))
        self.assertEqual(state['turn'], 1)
        self.assertEqual(self.rolls, [20])
        self.assertEqual(table.narrator.interpretations, [])
        self.assertEqual(len(table.narrator.narrations), 1)


class ConversationHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = Table(ConversationNarrator())
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(cls.table))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = 'http://127.0.0.1:' + str(cls.server.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.table.narrator = ConversationNarrator()
        self.table.game = Encounter(heroes=['fighter'], roller=lambda: 20, clock=lambda: 100.0)

    def post(self, path, payload, **headers):
        request = Request(self.url + path, data=json.dumps(payload).encode(),
                          headers={'Content-Type': 'application/json', **headers})
        with urlopen(request, timeout=3) as response:
            return json.load(response)

    def test_http_message_then_confirm_roll_contract(self):
        state = self.post('/api/message', message_request(self.table.state(), 'What lies beyond the gate?'))
        self.assertEqual(state['turn'], 0)
        self.assertIsNone(state['last_roll'])
        self.assertIsNone(state['pending_check'])
        self.table.narrator.result = check_result()
        state = self.post('/api/message', message_request(state, 'I imitate the guard captain.'))
        self.assertEqual(state['turn'], 0)
        self.assertIsNotNone(state['pending_check'])
        request = roll_request(state)
        state = self.post('/api/roll', request)
        self.assertEqual(state['turn'], 1)
        self.assertTrue(state['last_roll']['success'])
        with self.assertRaises(HTTPError) as error:
            self.post('/api/roll', request)
        self.assertEqual(error.exception.code, 409)

    def test_http_new_mutation_routes_keep_origin_and_validation_guards(self):
        self.table.narrator.result = check_result()
        state = self.table.message(message_request(self.table.state(), 'I imitate the guard captain.'))
        suggestion = {**message_request(state), 'action_id': 'shield'}
        for path, body in [('/api/message', message_request(state)), ('/api/suggestion', suggestion), ('/api/roll', roll_request(state))]:
            with self.subTest(path=path):
                before = self.table.state()
                with self.assertRaises(HTTPError) as error:
                    self.post(path, body, Origin='http://unrelated.example')
                self.assertEqual(error.exception.code, 403)
                self.assertEqual(self.table.state(), before)
                with self.assertRaises(HTTPError) as error:
                    self.post(path, [])
                self.assertEqual(error.exception.code, 400)
                self.assertEqual(self.table.state(), before)


if __name__ == '__main__':
    unittest.main()
