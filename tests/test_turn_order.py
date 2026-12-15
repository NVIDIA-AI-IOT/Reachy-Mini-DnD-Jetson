# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Five locations, rotating retry leads, and explicit dice confirmation."""
import copy
import threading
import unittest

from app import Table
from engine import Encounter, GameError
from tests.test_app import hero_request
from tests.test_conversation import ConversationNarrator, check_result, message_request, roll_request
from tests.test_engine import action


class TurnOrderTests(unittest.TestCase):
    def table(self, heroes=('fighter', 'rogue'), names=('Ada', 'Ben', 'Cleo', 'Dax', 'Eve'), roll=20):
        self.rolls = []
        table = Table(ConversationNarrator())
        table.game = Encounter(len(heroes), list(names[:len(heroes)]), list(heroes),
                               roller=lambda: self.rolls.append(roll) or roll,
                               clock=lambda: 100.0)
        return table

    def offer(self, table, action_id=None):
        state = table.state()
        actor = state['current_player_id']
        action_id = action_id or state['choices_by_player'][actor][0]['id']
        return table.suggestion(action(table.game, action_id, player_id=actor))

    def confirm(self, table):
        state = table.state()
        return table.roll(roll_request(state, player_id=state['current_player_id']))

    def assert_named_turn(self, state, name, *, handoff=False):
        text = next(message['text'] for message in reversed(state['messages']) if message['role'] == 'dm')
        self.assertIn(name, text)
        prefix = f'{name}, it’s your turn.' if handoff else name + ':'
        self.assertTrue(text.startswith(prefix), text)
        self.assertTrue(text.endswith('?'))

    def test_setup_and_reset_start_with_first_player_even_when_last_selected(self):
        table = self.table()
        state = table.new({'players': 3, 'names': ['Ada', 'Ben', 'Cleo']})
        self.assertIsNone(state['current_player_id'])
        for actor, hero in [('3', 'wizard'), ('2', 'rogue')]:
            state = table.hero(hero_request(state, actor, hero))
            self.assertIsNone(state['current_player_id'])
            self.assertEqual(state['status'], 'setup')
        state = table.hero(hero_request(state, '1', 'fighter'))
        self.assertEqual(state['current_player_id'], '1')
        self.assert_named_turn(state, 'Ada')
        self.offer(table)
        state = self.confirm(table)
        self.assertEqual(state['current_player_id'], '2')
        state = table.new({'players': 2, 'heroes': ['rogue', 'wizard']})
        self.assertEqual(state['current_player_id'], '1')
        self.assertEqual(state['turn'], 0)
        self.assertIsNone(state['pending_check'])
        self.assertIsNone(state['last_roll'])
        self.assertEqual(state['journey']['resolved'], [])
        self.assert_named_turn(state, 'Player 1')

    def test_one_to_five_heroes_each_need_five_successes_with_strict_rotation(self):
        for count in range(1, 6):
            heroes = ('fighter', 'rogue', 'wizard', 'fighter', 'rogue')[:count]
            with self.subTest(heroes=heroes):
                table = self.table(heroes)
                actors = [str(i + 1) for i in range(count)]
                positions = [0] * count
                for index in range(5 * count):
                    actor_index = index % count
                    actor = actors[actor_index]
                    before = table.state()
                    self.assertEqual(before['current_player_id'], actor)
                    self.assertEqual(before['turn'], positions[actor_index])
                    self.assert_named_turn(before, before['players'][actor_index]['name'], handoff=index > 0)
                    offered = self.offer(table)
                    self.assertEqual(offered['pending_check']['player_id'], actor)
                    self.assertEqual(len(self.rolls), index)
                    self.assertEqual(offered['players'], before['players'])
                    state = self.confirm(table)
                    positions[actor_index] += 1
                    self.assertEqual([p['journey_stage'] for p in state['players']], positions)
                    self.assertEqual(state['last_roll']['player_id'], actor)
                    self.assertEqual(len(self.rolls), index + 1)
                    self.assertEqual(state['action_count'], index + 1)
                    complete = index == 5 * count - 1
                    self.assertEqual(state['current_player_id'], None if complete else actors[(index + 1) % count])
                    self.assertEqual(state['status'], 'complete' if complete else 'active')
                self.assertEqual([p['status'] for p in state['players']], ['victory'] * count)
                self.assertEqual([r['player_id'] for r in state['journey']['resolved']], actors * 5)
                self.assertEqual([r['stage'] for r in state['journey']['resolved']], [stage for stage in range(5) for _ in actors])
                self.assertEqual(table.narrator.interpretations, [])
                self.assertEqual(len(table.narrator.narrations), 5 * count)

    def test_questions_garbage_and_replaced_plans_never_advance_or_pass_turn(self):
        table = self.table()
        baseline = table.state()
        first_offer = self.offer(table)
        old_roll = roll_request(first_offer, player_id='1')
        for text, kind in [('What is happening?', 'reply'), ('adaasdasd', 'clarify')]:
            table.narrator.result = {'kind': kind, 'text': 'Describe what you want Ada to try.', 'source': 'hermes'}
            state = table.message(message_request(table.state(), text))
            self.assertEqual(state['current_player_id'], '1')
            self.assertEqual(state['turn'], 0)
            self.assertIsNone(state['last_roll'])
            self.assertEqual(state['pending_check'], first_offer['pending_check'])
            self.assertEqual(state['players'], baseline['players'])
            self.assertEqual(state['journey'], baseline['journey'])
        table.narrator.result = check_result()
        offered = table.message(message_request(table.state(), 'I imitate the guard captain.'))
        self.assertEqual(offered['current_player_id'], '1')
        self.assertIsNotNone(offered['pending_check'])
        with self.assertRaises(GameError):
            table.roll({**old_roll, 'revision': offered['revision']})
        self.assertEqual(self.rolls, [])
        self.assertEqual(table.narrator.narrations, [])
        self.assertEqual(len(table.narrator.interpretations), 3)

    def test_all_action_entry_points_reject_out_of_turn_before_side_effects(self):
        table = self.table()
        offered = self.offer(table)
        requests = [
            (table.message, message_request(offered, 'I sneak past the gate.', player_id='2')),
            (table.suggestion, action(table.game, 'sneak', player_id='2')),
            (table.roll, roll_request(offered, player_id='2')),
            (table.action, action(table.game, 'sneak', player_id='2')),
        ]
        for method, payload in requests:
            before = table.state()
            with self.subTest(method=method.__name__), self.assertRaises(GameError) as error:
                method(payload)
            self.assertEqual(error.exception.status, 409)
            self.assertIn('Ada', str(error.exception))
            self.assertEqual(table.state(), before)
        self.assertEqual(self.rolls, [])
        self.assertEqual(table.narrator.interpretations, [])
        self.assertEqual(table.narrator.narrations, [])

    def test_handoff_waits_for_narration_and_no_second_player_roll_starts_automatically(self):
        table = self.table()
        started, release = threading.Event(), threading.Event()
        class SlowNarrator(ConversationNarrator):
            def narrate(self, context):
                started.set()
                release.wait(5)
                return super().narrate(context)
        table.narrator = SlowNarrator()
        offered = self.offer(table)
        payload = roll_request(offered)
        errors = []
        def roll():
            try:
                table.roll(payload)
            except Exception as exc:
                errors.append(exc)
        worker = threading.Thread(target=roll)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            state = table.state()
            self.assertEqual((state['turn'], state['journey']['stage']), (1, 1))
            self.assertEqual([p['journey_stage'] for p in state['players']], [1, 0])
            self.assertEqual(state['current_player_id'], '1')
            self.assertEqual(state['last_roll']['player_id'], '1')
            self.assertTrue(state['busy'])
            self.assertEqual(state['busy_phase'], 'narrating')
            with self.assertRaises(GameError):
                table.suggestion(action(table.game, 'sneak', player_id='2'))
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        state = table.state()
        self.assertEqual(state['current_player_id'], '2')
        self.assert_named_turn(state, 'Ben', handoff=True)
        self.assertFalse(state['busy'])
        self.assertIsNone(state['pending_check'])
        self.assertEqual(self.rolls, [20])
        self.assertEqual(len(table.narrator.narrations), 1)

    def test_every_hero_retires_on_own_third_setback_and_rotation_skips_retired(self):
        for count in range(1, 6):
            with self.subTest(players=count):
                table = self.table(('fighter', 'rogue', 'wizard', 'fighter', 'rogue')[:count], roll=1)
                health = [3] * count
                for index in range(3 * count):
                    actor_index = int(table.state()['current_player_id']) - 1
                    self.offer(table)
                    state = self.confirm(table)
                    health[actor_index] -= 1
                    self.assertEqual([p['hp'] for p in state['players']], health)
                    self.assertEqual(state['action_count'], index + 1)
                    self.assertEqual([p['journey_stage'] for p in state['players']], [0] * count)
                    self.assertEqual(state['status'], 'complete' if index == 3 * count - 1 else 'active')
                self.assertEqual(state['journey']['ending'], 'retreat')
                self.assertIsNone(state['current_player_id'])
                self.assertFalse(state['journey']['treasure_recovered'])
                self.assertEqual(len(self.rolls), 3 * count)

    def test_setback_holds_actor_then_next_hero_success_moves_only_that_hero(self):
        for count in range(1, 6):
            with self.subTest(players=count):
                heroes = ('wizard', 'rogue', 'fighter', 'wizard', 'rogue')[:count]
                table = self.table(heroes, roll=1)
                offered = self.offer(table, 'cast_spell')
                old_roll = roll_request(offered)
                failed = self.confirm(table)
                next_id = '1' if count == 1 else '2'
                self.assertEqual(failed['current_player_id'], next_id)
                self.assertEqual([p['hp'] for p in failed['players']], [2] + [3] * (count - 1))
                self.assertEqual([p['journey_stage'] for p in failed['players']], [0] * count)
                self.assertEqual(failed['players'][0]['spells_left'], 0)
                self.assertFalse(failed['journey']['resolved'][0]['crossed'])
                self.assert_named_turn(failed, failed['players'][int(next_id) - 1]['name'], handoff=True)
                with self.assertRaises(GameError):
                    table.roll({**old_roll, 'revision': failed['revision'], 'player_id': next_id})
                table.narrator.result = {'kind': 'reply', 'text': 'Your gate is locked.', 'source': 'hermes'}
                answered = table.message(message_request(failed, 'Why am I still at the gate?', player_id=next_id))
                for field in ('hp', 'turn', 'action_count', 'journey', 'players', 'current_player_id'):
                    self.assertEqual(answered[field], failed[field])
                table.game.roller = lambda: self.rolls.append(20) or 20
                self.offer(table, 'examine_rune' if count == 1 else 'pick_lock')
                passed = self.confirm(table)
                expected = [0] * count
                expected[int(next_id) - 1] = 1
                self.assertEqual([p['journey_stage'] for p in passed['players']], expected)
                self.assertEqual([p['hp'] for p in passed['players']], [2] + [3] * (count - 1))
                self.assertEqual([r['stage'] for r in passed['journey']['resolved']], [0, 0])
                self.assertEqual([r['crossed'] for r in passed['journey']['resolved']], [False, True])
                self.assertEqual(self.rolls, [1, 20])

    def test_finale_retry_can_win_escape_or_retreat_independently_for_every_player_count(self):
        for count in range(1, 6):
            for ending in ('victory', 'escape', 'retreat'):
                with self.subTest(players=count, ending=ending):
                    table = self.table(('fighter', 'rogue', 'wizard', 'fighter', 'rogue')[:count])
                    self.reach_finale(table)
                    table.game.roller = lambda: self.rolls.append(1) or 1
                    for _ in range(count):
                        self.offer(table)
                        self.confirm(table)
                    failed = table.state()
                    self.assertEqual([p['hp'] for p in failed['players']], [2] * count)
                    self.assertEqual([p['journey_stage'] for p in failed['players']], [4] * count)
                    self.assertEqual(failed['status'], 'active')
                    die = 1 if ending == 'retreat' else 20
                    table.game.roller = lambda: self.rolls.append(die) or die
                    for _ in range(count * (2 if ending == 'retreat' else 1)):
                        self.offer(table, 'flee' if ending == 'escape' else None)
                        state = self.confirm(table)
                    self.assertEqual([p['status'] for p in state['players']], [ending] * count)
                    self.assertEqual(state['journey']['ending'], ending)
                    self.assertEqual(state['journey']['treasure_recovered'], ending == 'victory')
                    self.assertEqual([p['hp'] for p in state['players']], [0 if ending == 'retreat' else 2] * count)
                    self.assertEqual(state['action_count'], (7 if ending == 'retreat' else 6) * count)
                    self.assertEqual(state['status'], 'complete')
                    self.assertIsNone(state['current_player_id'])
                    self.assertIsNone(state['pending_check'])

    def test_solo_player_keeps_lead_until_completion(self):
        table = self.table(('wizard',))
        for stage in range(5):
            self.assertEqual(table.state()['current_player_id'], '1')
            self.offer(table)
            state = self.confirm(table)
            self.assertEqual(state['current_player_id'], None if stage == 4 else '1')
        self.assertIsNone(state['pending_check'])
        self.assertEqual(len(self.rolls), 5)

    def test_duplicate_and_stale_requests_cannot_steal_the_next_turn(self):
        table = self.table()
        offered = self.offer(table)
        old = roll_request(offered)
        state = table.roll(old)
        before = copy.deepcopy(state)
        for request in [old, {**old, 'revision': state['revision']},
                        {**old, 'revision': state['revision'], 'player_id': '2'}]:
            with self.subTest(request=request), self.assertRaises(GameError) as error:
                table.roll(request)
            self.assertEqual(error.exception.status, 409)
            self.assertEqual(table.state(), before)
        stale_suggestion = action(table.game, 'sneak', player_id='2', revision=offered['revision'])
        with self.assertRaises(GameError):
            table.suggestion(stale_suggestion)
        self.assertEqual(table.state(), before)
        self.assertEqual(self.rolls, [20])

    def reach_finale(self, table):
        while any(p['journey_stage'] < 4 for p in table.game.players):
            choices = table.state()['choices']
            action_id = next(c['id'] for c in choices if c['id'] not in ('trust', 'question'))
            self.offer(table, action_id)
            self.confirm(table)
        self.rolls.clear()
        table.narrator.narrations.clear()

    def test_each_heros_final_check_decides_only_their_own_treasure(self):
        for count in range(1, 6):
            for die, flee, ending in ((20, False, 'victory'), (1, False, 'active'), (20, True, 'escape'), (1, True, 'active')):
                with self.subTest(players=count, die=die, flee=flee):
                    table = self.table(('fighter', 'rogue', 'wizard', 'fighter', 'rogue')[:count])
                    self.reach_finale(table)
                    table.game.secret_revealed = False
                    table.game.roller = lambda: self.rolls.append(die) or die
                    self.offer(table, 'flee' if flee else None)
                    state = self.confirm(table)
                    self.assertEqual(state['players'][0]['status'], ending)
                    self.assertEqual([p['status'] for p in state['players'][1:]], ['active'] * (count - 1))
                    self.assertEqual(state['action_count'], 4 * count + 1)
                    self.assertEqual(state['players'][0]['journey_stage'], 4 if ending == 'active' else 5)
                    self.assertEqual([p['journey_stage'] for p in state['players'][1:]], [4] * (count - 1))
                    self.assertEqual(state['status'], 'complete' if count == 1 and ending != 'active' else 'active')
                    self.assertEqual(self.rolls, [die])

    def test_failed_escape_keeps_exit_blocked_for_authored_and_custom_plans(self):
        for custom in (False, True):
            with self.subTest(custom=custom):
                table = self.table()
                self.reach_finale(table)
                table.game.secret_revealed = False
                actor = table.game.current_player_id
                table.game.roller = lambda: self.rolls.append(1) or 1
                if custom:
                    table.narrator.result = check_result(
                        skill='stealth', goal='escape', label='Sneak out through the doorway',
                        text='Try to escape through the doorway. Roll to see if Grit spots you.')
                    table.message(message_request(table.state(), 'I sneak out without the treasure.', player_id=actor))
                else:
                    self.offer(table, 'flee')
                state = self.confirm(table)
                context = table.narrator.narrations[-1]
                self.assertEqual((state['turn'], state['hp'], state['status']), (4, 3, 'active'))
                self.assertEqual([p['hp'] for p in state['players']], [2, 3])
                self.assertIsNone(state['journey']['ending'])
                self.assertFalse(context['location_advanced'])
                self.assertIn('blocks the exit', context['fallback_text'])
                self.assertNotIn('parting blow', context['fallback_text'])
                self.assertEqual([p['journey_stage'] for p in state['players']], [4, 4])
                self.assertNotEqual(state['current_player_id'], actor)

    def test_ward_frees_spirit_only_for_the_successful_hero_with_the_clue(self):
        for die, ending in ((20, 'victory'), (1, 'active')):
            table = self.table(('fighter', 'rogue', 'wizard'))
            self.reach_finale(table)
            table.game.secret_revealed = True
            table.game.roller = lambda: die
            self.offer(table, 'ward')
            state = self.confirm(table)
            self.assertEqual(state['players'][0]['status'], ending)
            self.assertEqual([p['status'] for p in state['players'][1:]], ['active', 'active'])
            self.assertEqual('frees the spirit' in table.narrator.narrations[-1]['transition_text'], ending == 'victory')

    def test_turn_switch_attempt_cannot_cancel_proposal_or_spend_spell(self):
        table = self.table(('wizard', 'rogue', 'fighter', 'wizard', 'rogue'))
        offered = self.offer(table, 'cast_spell')
        old_roll = roll_request(offered, player_id='1')
        for player_id in ('2', '3', '4', '5'):
            with self.assertRaises(GameError) as error:
                table.lead({'session_id': offered['session_id'], 'revision': offered['revision'], 'player_id': player_id})
            self.assertEqual(error.exception.status, 409)
            self.assertEqual(table.state(), offered)
        self.assertEqual(self.rolls, [])
        self.assertEqual(table.narrator.narrations, [])
        self.assertEqual(table.narrator.interpretations, [])
        state = table.roll(old_roll)
        self.assertEqual(state['current_player_id'], '2')
        self.assertEqual(state['action_count'], 1)
        self.assertEqual(state['players'][0]['spells_left'], 0)
        self.assertEqual([p['journey_stage'] for p in state['players']], [1, 0, 0, 0, 0])

    def test_lead_selection_rejects_stale_invalid_busy_or_finished_requests(self):
        table = self.table()
        baseline = table.state()
        body = {'session_id': baseline['session_id'], 'revision': baseline['revision'], 'player_id': '2'}
        for changes in ({'session_id': 'stale'}, {'revision': -1}, {'revision': True}, {'player_id': '9'}, {'player_id': None}):
            with self.subTest(changes=changes), self.assertRaises(GameError):
                table.lead({**body, **changes})
            self.assertEqual(table.state(), baseline)
        # Selecting the already active lead is harmless and leaves a pending check intact.
        offered = self.offer(table)
        same = table.lead({'session_id': offered['session_id'], 'revision': offered['revision'], 'player_id': '1'})
        self.assertEqual(same, offered)
        context = table.game.begin_roll(roll_request(same, player_id='1'))
        busy = table.state()
        with self.assertRaises(GameError):
            table.lead({'session_id': busy['session_id'], 'revision': busy['revision'], 'player_id': '2'})
        self.assertEqual(table.state(), busy)
        table.game.finish_action({'text': context['fallback_text'], 'source': 'scripted'})
        while table.game.status == 'active':
            self.offer(table)
            self.confirm(table)
        finished = table.state()
        with self.assertRaises(GameError):
            table.lead({'session_id': finished['session_id'], 'revision': finished['revision'], 'player_id': '2'})
        self.assertEqual(table.state(), finished)



if __name__ == '__main__':
    unittest.main()
