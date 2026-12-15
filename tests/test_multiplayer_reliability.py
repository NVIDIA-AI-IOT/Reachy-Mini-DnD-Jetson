# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Adversarial shared-table cases, with no model calls, audio, or robot access."""
import itertools
import json
import os
import socket
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import Table, main, make_handler
from engine import Encounter, GameError, MAX_HISTORY_EVENTS, MAX_HISTORY_MESSAGES
from tests.test_app import hero_request
from tests.test_conversation import ConversationNarrator, message_request, roll_request
from tests.test_engine import action


class RecordingSpeech:
    def __init__(self):
        self.spoken = []
        self.cancelled = []

    def say(self, session_id, text, *, cue='speaking'):
        self.spoken.append((session_id, text))

    def cancel(self, session_id):
        self.cancelled.append(session_id)


class MultiplayerPathsTests(unittest.TestCase):
    def test_independent_oracle_covers_class_combinations_retries_and_five_players(self):
        """Exhaustive 2/3-player classes plus mixed 4/5-player schedules; no shared oracle state."""
        schedules = 0
        for count in range(2, 6):
            combinations = (itertools.product(('fighter', 'rogue', 'wizard'), repeat=count)
                            if count <= 3 else [('fighter', 'rogue', 'wizard', 'fighter', 'wizard')[:count]])
            for heroes in combinations:
                for outcomes in itertools.product((False, True), repeat=7):
                    with self.subTest(heroes=heroes, outcomes=outcomes):
                        schedules += 1
                        game = Encounter(count, heroes=list(heroes), clock=lambda: 100.0)
                        health, positions, attempts = [3] * count, [0] * count, [0] * count
                        statuses, spent, recorded = ['active'] * count, [False] * count, []
                        actor_index = 0
                        while any(status == 'active' for status in statuses):
                            actor = str(actor_index + 1)
                            self.assertEqual(game.current_player_id, actor)
                            before = game.public()
                            self.assertEqual((before['hp'], before['turn']), (health[actor_index], positions[actor_index]))
                            choice = before['choices'][0]['id']
                            proposed = game.offer_suggestion(action(game, choice, player_id=actor))
                            self.assertEqual(proposed['players'], before['players'])
                            self.assertEqual(proposed['action_count'], sum(attempts))
                            success = outcomes[(attempts[actor_index] + actor_index) % 7]
                            game.roller = lambda: 20 if success else 1
                            recorded.append((actor, positions[actor_index], success))
                            context = game.begin_roll(roll_request(proposed, player_id=actor))
                            game.finish_action({'text': context['fallback_text'], 'source': 'scripted'})
                            attempts[actor_index] += 1
                            health[actor_index] -= int(not success)
                            positions[actor_index] += int(success)
                            spent[actor_index] |= choice == 'cast_spell'
                            if health[actor_index] == 0:
                                statuses[actor_index] = 'retreat'
                            elif positions[actor_index] == 5:
                                statuses[actor_index] = 'victory'
                            state = game.public()
                            self.assertEqual([p['hp'] for p in state['players']], health)
                            self.assertEqual([p['journey_stage'] for p in state['players']], positions)
                            self.assertEqual([p['status'] for p in state['players']], statuses)
                            self.assertEqual(state['action_count'], sum(attempts))
                            self.assertEqual(state['last_roll']['player_id'], actor)
                            self.assertEqual(state['last_roll']['success'], success)
                            self.assertIsNone(state['pending_check'])
                            self.assertFalse(state['busy'])
                            for index, player in enumerate(state['players']):
                                self.assertEqual(player['hero'], heroes[index])
                                if heroes[index] == 'wizard':
                                    self.assertEqual(player['spells_left'], int(not spent[index]))
                                else:
                                    self.assertNotIn('spells_left', player)
                            active = any(status == 'active' for status in statuses)
                            self.assertEqual(state['status'], 'active' if active else 'complete')
                            if active:
                                for offset in range(1, count + 1):
                                    candidate = (actor_index + offset) % count
                                    if statuses[candidate] == 'active':
                                        actor_index = candidate
                                        break
                                self.assertEqual(state['current_player_id'], str(actor_index + 1))
                            else:
                                self.assertIsNone(state['current_player_id'])
                        self.assertEqual([(r['player_id'], r['stage'], r['success']) for r in game.resolved], recorded)
                        self.assertLessEqual(sum(attempts), 7 * count)
                        frozen = game.public()
                        with self.assertRaises(GameError):
                            game.offer_suggestion(action(game))
                        self.assertEqual(game.public(), frozen)
        self.assertEqual(schedules, 4864)

    def test_long_conversation_remains_bounded_and_still_speaks_next_roll_and_handoff(self):
        speaker = RecordingSpeech()
        table = Table(ConversationNarrator(), speech=speaker)
        table.game = Encounter(3, ['Adi', 'Mira', 'Sol'], ['fighter', 'wizard', 'rogue'],
                               roller=lambda: 20, clock=lambda: 100.0)
        for index in range(MAX_HISTORY_MESSAGES + MAX_HISTORY_EVENTS):
            table.narrator.result = {'kind': 'clarify', 'text': f'Clarification {index}.',
                                     'source': 'scripted', 'error': 'The model is temporarily unavailable.'}
            table.message(message_request(table.state(), f'Question {index}?'))
        state = table.state()
        self.assertLessEqual(len(table.game.messages), MAX_HISTORY_MESSAGES)
        self.assertLessEqual(len(table.game.events), MAX_HISTORY_EVENTS)
        self.assertEqual(len(speaker.spoken), MAX_HISTORY_MESSAGES + MAX_HISTORY_EVENTS)
        self.assertNotIn('Question 0?', json.dumps(state))
        self.assertIn('Question 399?', json.dumps(state))
        self.assertEqual((state['turn'], state['action_count'], state['hp']), (0, 0, 3))
        self.assertEqual(state['current_player_id'], '1')
        self.assertLess(len(json.dumps(state).encode()), 100_000)
        # Crossing the retention boundary must not suppress this new spoken turn.
        table.suggestion(action(table.game, 'shield'))
        speaker.spoken.clear()
        before = table.state()
        state = table.roll(roll_request(before))
        self.assertEqual(len(speaker.spoken), 1)
        self.assertIn('Adi', speaker.spoken[0][1])
        self.assertIn('Mira, it’s your turn.', speaker.spoken[0][1])
        self.assertIn('gate', speaker.spoken[0][1].lower())
        self.assertEqual([p['journey_stage'] for p in state['players']], [1, 0, 0])
        self.assertNotRegex(speaker.spoken[0][1].lower(), r'\bnix\b')
        self.assertFalse(any(message['role'] == 'companion' for message in state['messages']))
        self.assertEqual((state['turn'], state['current_player_id']), (0, '2'))
        self.assertLessEqual(len(state['messages']), MAX_HISTORY_MESSAGES)

    def test_old_narration_fallback_count_survives_event_retention(self):
        class Unavailable(ConversationNarrator):
            def narrate(self, context):
                return {'text': context['fallback_text'], 'source': 'scripted', 'error': 'Model unavailable.'}
        table = Table(Unavailable())
        table.game = Encounter(2, heroes=['fighter', 'rogue'], roller=lambda: 20)
        table.suggestion(action(table.game, 'shield'))
        table.roll(roll_request(table.state()))
        table.narrator.result = {'kind': 'clarify', 'text': 'Please explain.', 'source': 'scripted', 'error': 'Unavailable.'}
        for _ in range(MAX_HISTORY_EVENTS + 1):
            table.message(message_request(table.state(), player_id='2'))
        state = table.state()
        self.assertEqual(state['narration_fallback_count'], 1)
        self.assertNotIn('narration_fallback', [e['type'] for e in state['events']])

    def test_failed_speech_start_is_distinct_from_intentionally_disabled_audio(self):
        table = Table(ConversationNarrator(), speech_error='Reachy speech could not start. Check speech setup.')
        state = table.state()
        self.assertTrue(state['speech']['enabled'])
        self.assertFalse(state['speech']['available'])
        self.assertIn('could not start', state['speech']['error'])
        # A new party must not hide a process-wide startup failure.
        state = table.new({'players': 3})
        self.assertTrue(state['speech']['enabled'])
        self.assertFalse(state['speech']['available'])

    def test_speech_health_is_visible_without_disabling_multiplayer_chat(self):
        class Speaker(RecordingSpeech):
            def health(self):
                return {'available': False, 'error': 'Worker stopped. Restart the chat service.'}
        table = Table(ConversationNarrator())
        self.assertEqual(table.state()['speech'], {'enabled': False, 'available': False, 'error': None})
        table.speech = Speaker()
        table.game = Encounter(2, heroes=['fighter', 'rogue'], roller=lambda: 20)
        self.assertEqual(table.state()['speech'], {'enabled': True, 'available': False,
                                                 'error': 'Worker stopped. Restart the chat service.'})
        table.suggestion(action(table.game, 'shield'))
        state = table.roll(roll_request(table.state()))
        self.assertEqual((state['turn'], state['current_player_id']), (0, '2'))
        self.assertFalse(state['speech']['available'])
        table.speech.health = lambda: (_ for _ in ()).throw(RuntimeError('Disconnected'))
        with self.assertLogs(level='ERROR'):
            state = table.state()
        self.assertFalse(state['speech']['available'])
        self.assertTrue(state['speech']['enabled'])

    def test_invalid_narration_cannot_poison_state_or_leave_turn_busy(self):
        for text in ('bad\ud800text', 'bad\x00text', 'x' * 901, '', '   '):
            with self.subTest(text=repr(text[:20])):
                class Invalid(ConversationNarrator):
                    def narrate(self, context):
                        return {'text': text, 'source': 'hermes'}
                table = Table(Invalid())
                table.game = Encounter(2, heroes=['fighter', 'wizard'], roller=lambda: 20)
                table.suggestion(action(table.game, 'shield'))
                with self.assertLogs(level='ERROR'):
                    state = table.roll(roll_request(table.state()))
                json.dumps(state, ensure_ascii=False).encode('utf-8')
                self.assertFalse(state['busy'])
                self.assertEqual((state['turn'], state['current_player_id']), (0, '2'))
                self.assertEqual(state['narration_fallback_count'], 1)


class StartupHealthTests(unittest.TestCase):
    def test_main_preserves_speech_startup_failure_in_table_health(self):
        with patch.dict(os.environ, {'DND_SPEECH': '1'}), patch('sys.argv', ['app.py']), \
             patch('speech.Speech', side_effect=RuntimeError('Missing speech interpreter')), \
             patch('app.Table') as table_factory, patch('app.ThreadingHTTPServer') as server_factory:
            server_factory.return_value.serve_forever.side_effect = KeyboardInterrupt
            with self.assertLogs(level='ERROR'):
                main()
            settings = table_factory.call_args.kwargs
            self.assertIsNone(settings['speech'])
            self.assertIn('could not start', settings['speech_error'])
            server_factory.return_value.server_close.assert_called_once()


class MultiplayerHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = Table(ConversationNarrator())
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(cls.table))
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(3)

    def setUp(self):
        self.table.narrator = ConversationNarrator()
        self.table.speech = RecordingSpeech()
        self.rolls = []
        self.table.game = Encounter(3, ['Adi', 'Mira', 'Sol'], ['wizard', 'wizard', 'fighter'],
                                    roller=lambda: self.rolls.append(1) or 1, clock=lambda: 100.0)

    def post(self, path, body):
        request = Request(self.url + path, json.dumps(body).encode(), {'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def race(self, requests):
        barrier = threading.Barrier(len(requests))
        def send(item):
            barrier.wait(3)
            return self.post(*item)
        with ThreadPoolExecutor(max_workers=len(requests)) as pool:
            return list(pool.map(send, requests))

    def test_simultaneous_confirmations_roll_and_spend_exactly_once(self):
        for count in (2, 3, 4, 5):
            with self.subTest(players=count):
                self.table.game = Encounter(count, heroes=['wizard'] * count,
                                            roller=lambda: self.rolls.append(1) or 1, clock=lambda: 100.0)
                self.rolls.clear()
                self.table.narrator.narrations.clear()
                self.table.suggestion(action(self.table.game, 'cast_spell'))
                request = roll_request(self.table.state())
                responses = self.race([('/api/roll', request)] * 8)
                self.assertEqual(sorted(code for code, _ in responses), [200] + [409] * 7)
                state = self.table.state()
                self.assertEqual(self.rolls, [1])
                self.assertEqual((state['hp'], state['turn'], state['action_count']), (3, 0, 1))
                self.assertEqual([p['spells_left'] for p in state['players']], [0] + [1] * (count - 1))
                self.assertEqual([p['hp'] for p in state['players']], [2] + [3] * (count - 1))
                self.assertEqual(state['current_player_id'], '2')
                self.assertEqual(len(self.table.narrator.narrations), 1)

    def test_simultaneous_hero_choices_conflict_then_retry_without_losing_selection(self):
        for count in (2, 3, 4, 5):
            with self.subTest(players=count):
                self.table.game = Encounter(count)
                before = self.table.state()
                requests = [('/api/hero', hero_request(before, str(i + 1), hero))
                            for i, hero in enumerate(('fighter', 'rogue', 'wizard', 'fighter', 'rogue')[:count])]
                responses = self.race(requests)
                self.assertEqual(sorted(code for code, _ in responses), [200] + [409] * (count - 1))
                self.assertEqual(sum(p['hero'] is not None for p in self.table.game.players), 1)
                for i, (code, _) in enumerate(responses):
                    if code == 409:
                        state = self.table.state()
                        payload = {**requests[i][1], 'revision': state['revision']}
                        self.assertEqual(self.post('/api/hero', payload)[0], 200)
                state = self.table.state()
                self.assertEqual([p['hero'] for p in state['players']], list(('fighter', 'rogue', 'wizard', 'fighter', 'rogue')[:count]))
                self.assertEqual((state['status'], state['current_player_id'], state['turn']), ('active', '1', 0))

    def test_reset_guard_rejects_stale_and_partial_snapshots(self):
        state = self.table.state()
        request = {'players': 2, 'session_id': state['session_id'], 'revision': state['revision']}
        responses = self.race([('/api/new', request)] * 3)
        self.assertEqual(sorted(code for code, _ in responses), [200, 409, 409])
        fresh = self.table.state()
        self.assertNotEqual(fresh['session_id'], state['session_id'])
        self.assertEqual(len(self.table.speech.cancelled), 1)
        for invalid in ({'session_id': fresh['session_id']}, {'revision': fresh['revision']},
                        {'session_id': fresh['session_id'], 'revision': True}, request):
            self.assertEqual(self.post('/api/new', invalid)[0], 409)
            self.assertEqual(self.table.state(), fresh)
        # Existing command-line integrations may intentionally request a fresh table.
        self.assertEqual(self.post('/api/new', {'players': 3})[0], 200)

    def test_forbidden_handoff_cannot_race_or_cancel_roll_confirmation(self):
        for _ in range(10):
            self.setUp()
            self.table.suggestion(action(self.table.game, 'cast_spell'))
            state = self.table.state()
            lead = {'session_id': state['session_id'], 'revision': state['revision'], 'player_id': '2'}
            responses = self.race([('/api/roll', roll_request(state)), ('/api/lead', lead)])
            self.assertEqual([code for code, _ in responses], [200, 409])
            final = self.table.state()
            self.assertEqual(final['current_player_id'], '2')
            self.assertIsNone(final['pending_check'])
            self.assertEqual((final['turn'], final['hp'], self.rolls), (0, 3, [1]))
            self.assertEqual(final['players'][0]['spells_left'], 0)
            self.assertEqual([p['hp'] for p in final['players']], [2, 3, 3])

    def test_reset_during_interpretation_or_narration_discards_old_text_and_speech(self):
        for phase in ('interpreting', 'narrating'):
            for count in (2, 3, 4, 5):
                with self.subTest(phase=phase, players=count):
                    started, release = threading.Event(), threading.Event()
                    class Gated(ConversationNarrator):
                        def interpret(self, context):
                            if phase == 'interpreting':
                                started.set()
                                if not release.wait(5):
                                    raise RuntimeError('Test gate was not released')
                            return {'kind': 'reply', 'text': 'OLD SESSION TEXT', 'source': 'hermes'}
                        def narrate(self, context):
                            if phase == 'narrating':
                                started.set()
                                if not release.wait(5):
                                    raise RuntimeError('Test gate was not released')
                            return {'text': 'OLD SESSION TEXT', 'source': 'hermes'}
                    self.setUp()
                    self.table.narrator = Gated()
                    if phase == 'interpreting':
                        path, payload = '/api/message', message_request(self.table.state())
                    else:
                        self.table.suggestion(action(self.table.game, 'cast_spell'))
                        path, payload = '/api/roll', roll_request(self.table.state())
                    responses = []
                    worker = threading.Thread(target=lambda: responses.append(self.post(path, payload)))
                    worker.start()
                    try:
                        self.assertTrue(started.wait(2))
                        busy = self.table.state()
                        self.assertTrue(busy['busy'])
                        self.assertEqual(busy['busy_phase'], phase)
                        # Even a client with the latest revision cannot mutate the busy turn.
                        mutations = [('/api/message', message_request(busy)),
                                     ('/api/suggestion', action(self.table.game, 'cast_spell')),
                                     ('/api/lead', {'session_id': busy['session_id'], 'revision': busy['revision'], 'player_id': '2'})]
                        for route, request in mutations:
                            self.assertEqual(self.post(route, request)[0], 409)
                        status, fresh = self.post('/api/new', {'players': count, 'heroes': ['wizard'] * count,
                                                              'session_id': busy['session_id'], 'revision': busy['revision']})
                        self.assertEqual(status, 200)
                        self.assertEqual((fresh['turn'], fresh['hp'], fresh['busy']), (0, 3, False))
                        # The old inference slot cannot block a new party's deterministic buttons.
                        self.table.game.roller = lambda: 20
                        _, proposal = self.post('/api/suggestion', action(self.table.game, 'cast_spell'))
                        status, progressed = self.post('/api/roll', roll_request(proposal))
                        self.assertEqual(status, 200)
                        self.assertEqual((progressed['turn'], progressed['current_player_id']), (0, '2'))
                    finally:
                        release.set()
                        worker.join(3)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(responses[0][0], 200)
                    current = self.table.state()
                    self.assertEqual(current['session_id'], fresh['session_id'])
                    self.assertEqual(current['turn'], 0)
                    self.assertEqual(current['players'][0]['journey_stage'], 1)
                    self.assertNotIn('OLD SESSION TEXT', json.dumps(current))
                    self.assertNotIn('OLD SESSION TEXT', json.dumps(self.table.speech.spoken))
                    self.assertFalse(self.table.inference_lock.locked())

    def raw_request(self, headers, body=b'', *, shutdown=False):
        with socket.create_connection(self.server.server_address, timeout=2) as connection:
            connection.settimeout(2)
            connection.sendall((f'POST /api/new HTTP/1.1\r\nHost: 127.0.0.1:{self.server.server_port}\r\n'
                                'Content-Type: application/json\r\n' + headers + '\r\n').encode() + body)
            if shutdown:
                connection.shutdown(socket.SHUT_WR)
            data = b''
            while True:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                data += chunk
            return int(data.split(b' ', 2)[1]), data

    def test_incomplete_slow_and_ambiguous_http_bodies_do_not_mutate_table(self):
        before = self.table.state()
        with patch('app.REQUEST_TIMEOUT_SECONDS', 0.15):
            code, _ = self.raw_request('Content-Length: 100\r\n', b'{')
        self.assertEqual(code, 408)
        for headers, body, shutdown in (
            ('Content-Length: 100\r\n', b'{}', True),
            ('Content-Length: 2\r\nContent-Length: 2\r\n', b'{}', False),
            ('Content-Length: 2\r\nTransfer-Encoding: chunked\r\n', b'{}', False),
            ('Content-Length: 5000\r\n', b'', False),
        ):
            with self.subTest(headers=headers):
                code, _ = self.raw_request(headers, body, shutdown=shutdown)
                self.assertEqual(code, 400)
        self.assertEqual(self.table.state(), before)
        with urlopen(self.url + '/api/health', timeout=2) as response:
            self.assertEqual(response.status, 200)


if __name__ == '__main__':
    unittest.main()
