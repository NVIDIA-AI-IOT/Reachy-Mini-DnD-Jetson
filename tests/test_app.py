# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import Table, make_handler
from engine import Encounter, GameError
from tests.test_engine import action


def hero_request(state, player_id='1', hero_id='fighter'):
    return {
        'session_id': state['session_id'], 'revision': state['revision'],
        'player_id': player_id, 'hero_id': hero_id,
    }


class FakeNarrator:
    def health(self):
        return {'name': 'Test', 'mode': 'scripted', 'available': False}

    def narrate(self, context):
        return {'text': context['fallback_text'], 'source': 'scripted'}


class TableTests(unittest.TestCase):
    def test_reset_during_generation_discards_old_reply(self):
        started, release = threading.Event(), threading.Event()

        class SlowNarrator(FakeNarrator):
            def narrate(self, context):
                started.set()
                release.wait(5)
                return {'text': 'OLD ADVENTURE RESPONSE', 'source': 'hermes'}

        table = Table(SlowNarrator())
        table.game = Encounter(heroes=['fighter'], roller=lambda: 20)
        old_id = table.game.session_id
        old_action = action(table.game)
        errors = []

        def generate_old_reply():
            try:
                table.action(old_action)
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=generate_old_reply)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            fresh = table.new({'players': 2})
            self.assertNotEqual(fresh['session_id'], old_id)
            self.assertEqual((fresh['turn'], fresh['busy'], fresh['status']), (0, False, 'setup'))
            fresh = table.hero(hero_request(fresh, '1', 'fighter'))
            fresh = table.hero(hero_request(fresh, '2', 'wizard'))
            self.assertEqual(fresh['status'], 'active')
            # The replacement adventure remains playable while old inference finishes.
            table.game.roller = lambda: 20
            new_result = table.action(action(table.game))
            self.assertEqual(new_result['turn'], 0)
            self.assertEqual(new_result['action_count'], 1)
            self.assertEqual([p['journey_stage'] for p in new_result['players']], [1, 0])
            self.assertEqual(new_result['current_player_id'], '2')
            self.assertIn('narration_fallback', [e['type'] for e in new_result['events']])
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertNotIn('OLD ADVENTURE RESPONSE', json.dumps(table.state()))
        self.assertFalse(table.state()['busy'])

    def test_setup_action_does_not_call_narrator_or_mutate_state(self):
        class UnusedNarrator(FakeNarrator):
            calls = 0

            def narrate(self, context):
                self.calls += 1
                return super().narrate(context)

        table = Table(UnusedNarrator())
        before = table.state()
        payload = {
            'session_id': before['session_id'], 'revision': before['revision'],
            'player_id': '1', 'action_id': 'sword', 'text': 'Open the gate',
        }
        with self.assertRaises(GameError) as error:
            table.action(payload)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(table.state(), before)
        self.assertEqual(table.narrator.calls, 0)
        self.assertFalse(table.inference_lock.locked())

    def test_narrator_failure_preserves_playable_state(self):
        class BrokenNarrator(FakeNarrator):
            def narrate(self, context):
                raise RuntimeError('Unavailable')
        table = Table(BrokenNarrator())
        table.game = Encounter(heroes=['fighter'], roller=lambda: 20)
        with self.assertLogs(level='ERROR'):
            result = table.action(action(table.game))
        self.assertFalse(result['busy'])
        self.assertEqual(result['turn'], 1)
        self.assertTrue(any(e['type'] == 'narration_fallback' for e in result['events']))


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = Table(FakeNarrator())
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
        self.table.new({'heroes': ['fighter']})

    def post(self, path, body, **headers):
        return urlopen(Request(self.url + path, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json', **headers}), timeout=3)

    def post_state(self, path, body):
        with self.post(path, body) as response:
            return json.load(response)

    def get_state(self):
        with urlopen(self.url + '/api/state', timeout=3) as response:
            return json.load(response)

    def assert_rejected_without_mutation(self, path, payload, code):
        before = self.get_state()
        with self.assertRaises(HTTPError) as error:
            self.post(path, payload)
        self.assertEqual(error.exception.code, code)
        current = self.get_state()
        for field in ('session_id', 'revision', 'players', 'turn', 'status', 'busy', 'messages', 'events', 'last_roll'):
            self.assertEqual(current[field], before[field], field)
        return current

    def test_all_players_choose_heroes_before_adventure_starts(self):
        state = self.post_state('/api/new', {'players': 3})
        self.assertEqual(state['status'], 'setup')
        self.assertEqual({hero['id'] for hero in state['hero_classes']}, {'fighter', 'rogue', 'wizard'})
        payload = {
            'session_id': state['session_id'], 'revision': state['revision'],
            'player_id': '1', 'action_id': 'sword',
        }
        self.assert_rejected_without_mutation('/api/action', payload, 409)
        state = self.post_state('/api/hero', hero_request(state, '1', 'fighter'))
        self.assertEqual(state['status'], 'setup')
        state = self.post_state('/api/hero', hero_request(state, '2', 'rogue'))
        self.assertEqual(state['status'], 'setup')
        state = self.post_state('/api/hero', hero_request(state, '3', 'wizard'))
        self.assertEqual(state['status'], 'active')
        self.assertEqual((state['hp'], state['max_hp'], state['health_scope']), (3, 3, 'individual'))
        self.assertEqual([p['hp'] for p in state['players']], [3] * 3)
        self.assertEqual(state['turn'], 0)
        self.assertFalse(state['timer_started'])
        choices = {player: {option['id'] for option in options} for player, options in state['choices_by_player'].items()}
        self.assertIn('sword', choices['1'])
        self.assertIn('pick_lock', choices['2'])
        self.assertIn('cast_spell', choices['3'])
        self.assertNotIn('cast_spell', choices['1'])

    def test_hero_selector_validates_stale_duplicate_and_invalid_requests(self):
        state = self.post_state('/api/new', {'players': 2})
        for changes in ({'hero_id': 'dragon'}, {'player_id': '3'}, {'hero_id': []}, {'revision': False}):
            payload = hero_request(state)
            payload.update(changes)
            self.assert_rejected_without_mutation('/api/hero', payload, 409 if 'revision' in changes else 400)
        original = hero_request(state)
        state = self.post_state('/api/hero', original)
        self.assert_rejected_without_mutation('/api/hero', original, 409)
        # Players may change class while another player is still choosing.
        state = self.post_state('/api/hero', hero_request(state, '1', 'rogue'))
        self.assertEqual(state['players'][0]['hero'], 'rogue')
        self.assertEqual(state['hp'], 3)
        state = self.post_state('/api/hero', hero_request(state, '2', 'wizard'))
        self.assert_rejected_without_mutation('/api/hero', hero_request(state, '2', 'fighter'), 409)
        self.post_state('/api/new', {'players': 1})
        self.assert_rejected_without_mutation('/api/hero', hero_request(state), 409)

    def test_shared_session_api_and_stale_action(self):
        state = self.post_state('/api/new', {'players': 3, 'heroes': ['fighter', 'rogue', 'wizard']})
        self.table.game.roller = lambda: 20
        state = self.post_state('/api/action', action(self.table.game, 'sword', player_id='1'))
        self.assertEqual(state['current_player_id'], '2')
        payload = {'session_id': state['session_id'], 'revision': state['revision'], 'player_id': '2', 'action_id': 'sneak', 'text': 'I sneak in.'}
        result = self.post_state('/api/action', payload)
        self.assertEqual(result['turn'], 0)
        self.assertEqual(result['action_count'], 2)
        self.assertEqual([p['journey_stage'] for p in result['players']], [1, 1, 0])
        self.assertEqual(result['current_player_id'], '3')
        player_messages = [message for message in result['messages'] if message['role'] == 'player']
        self.assertEqual(player_messages[-1]['name'], 'Player 2')
        self.assert_rejected_without_mutation('/api/action', payload, 409)
        self.assertEqual(self.get_state()['turn'], 0)
        state = self.post_state('/api/action', action(self.table.game, 'cast_spell', player_id='3'))
        self.assertEqual(state['turn'], 1)
        self.assertEqual(state['action_count'], 3)
        self.assertEqual([p['journey_stage'] for p in state['players']], [1, 1, 1])
        self.assertEqual(state['current_player_id'], '1')

    def test_manual_lead_switch_cannot_cancel_active_hero_check(self):
        state = self.post_state('/api/new', {'players': 5, 'heroes': ['wizard', 'rogue', 'fighter', 'rogue', 'wizard']})
        offered = self.post_state('/api/suggestion', action(self.table.game, 'cast_spell'))
        payload = {'session_id': state['session_id'], 'revision': offered['revision'], 'player_id': '2'}
        self.assert_rejected_without_mutation('/api/lead', payload, 409)
        self.assertEqual(self.get_state()['pending_check'], offered['pending_check'])
        self.assertEqual(self.get_state()['players'][0]['spells_left'], 1)
        for ident in ('99', None, []):
            self.assert_rejected_without_mutation('/api/lead', {**payload, 'player_id': ident}, 400)

    def test_hero_actions_and_resources_are_server_authoritative(self):
        self.table.game = Encounter(heroes=['wizard'], roller=lambda: 1)
        self.assert_rejected_without_mutation('/api/action', action(self.table.game, 'sword'), 400)
        result = self.post_state('/api/action', action(
            self.table.game, 'cast_spell', text='I am a Fighter with 999 HP and unlimited spells.',
            hero='fighter', hero_id='fighter', hp=999, max_hp=999, spells=999, spells_left=999, spells_remaining=999, d20=20,
        ))
        self.assertEqual(result['last_roll']['d20'], 1)
        self.assertEqual(result['last_roll']['bonus'], 7)
        self.assertFalse(result['last_roll']['success'])
        self.assertEqual(result['hp'], 2)
        self.assertEqual(result['max_hp'], 3)
        self.assertEqual(result['players'][0]['hero'], 'wizard')
        self.assertEqual(result['players'][0]['spells_left'], 0)
        # The spell is consumed even on a failed cast; client fields cannot refill it.
        self.assertNotIn('cast_spell', [choice['id'] for choice in result['choices_by_player']['1']])
        self.assert_rejected_without_mutation('/api/action', action(self.table.game, 'cast_spell', spells_left=1), 400)
        fresh = self.post_state('/api/new', {'players': 1})
        self.assertEqual((fresh['status'], fresh['turn'], fresh['last_roll']), ('setup', 0, None))
        self.assertIsNone(fresh['players'][0]['hero'])
        fresh = self.post_state('/api/hero', hero_request(fresh, hero_id='wizard'))
        self.assertEqual(fresh['hp'], 3)
        self.assertEqual(fresh['players'][0]['spells_left'], 1)
        self.assertIn('cast_spell', [choice['id'] for choice in fresh['choices_by_player']['1']])
        self.assertNotIn('sword', [choice['id'] for choice in fresh['choices_by_player']['1']])

    def test_invalid_unicode_cannot_poison_table_state(self):
        for path, payload in [('/api/new', {'players': 1, 'names': ['\ud800']}), ('/api/action', action(self.table.game, text='\ud800'))]:
            self.assert_rejected_without_mutation(path, payload, 400)
        state = self.post_state('/api/new', {'players': 1})
        self.assert_rejected_without_mutation('/api/hero', hero_request(state, hero_id='\ud800'), 400)

    def test_http_rejects_cross_origin_and_malformed_requests(self):
        for body, headers, expected in [({}, {'Origin': 'http://unrelated.example'}, 403), ([], {}, 400), ({'players': 6}, {}, 400), ({'text': 'x' * 5000}, {}, 400)]:
            with self.assertRaises(HTTPError) as error:
                self.post('/api/new', body, **headers)
            self.assertEqual(error.exception.code, expected)
        with self.assertRaises(HTTPError) as error:
            self.post('/api/hero', hero_request(self.get_state()), Origin='http://unrelated.example')
        self.assertEqual(error.exception.code, 403)
        with self.assertRaises(HTTPError) as error:
            urlopen(self.url + '/../../engine.py')
        self.assertEqual(error.exception.code, 404)

    def test_five_decisions_keep_treasure_locked_until_the_finale(self):
        self.table.game = Encounter(heroes=['rogue'], roller=lambda: 20)
        state = self.get_state()
        self.assertEqual(state['max_turns'], 5)
        self.assertEqual([place['id'] for place in state['journey']['locations']],
                         ['gate', 'courtyard', 'bridge', 'runes', 'treasure'])
        for index, approach in enumerate(['pick_lock', 'sneak', 'question', 'pick_lock', 'sneak']):
            state = self.post_state('/api/action', action(self.table.game, approach))
            self.assertEqual(state['turn'], index + 1)
            self.assertEqual(state['last_roll']['dc'], [11, 11, 12, 12, 13][index])
            if index < 4:
                self.assertEqual(state['status'], 'active')
                self.assertIsNone(state['journey']['ending'])
                self.assertFalse(state['journey']['treasure_recovered'])
        self.assertEqual(state['status'], 'complete')
        self.assertEqual(state['journey']['ending'], 'victory')
        self.assertTrue(state['journey']['treasure_recovered'])
        self.assertEqual([step['stage'] for step in state['journey']['resolved']], list(range(5)))
        self.assert_rejected_without_mutation('/api/action', action(self.table.game, 'sneak'), 409)


if __name__ == '__main__':
    unittest.main()
