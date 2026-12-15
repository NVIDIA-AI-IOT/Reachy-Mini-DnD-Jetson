# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Speech receives committed DM replies; these tests never load robot or TTS code."""
import signal
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import ADVENTURE_WELCOME, Table, main
from engine import SCENES, GameError
from tests.test_app import hero_request
from tests.test_conversation import ConversationNarrator, check_result, message_request, roll_request
from tests.test_engine import action, resolve


class FakeSpeech:
    def __init__(self):
        self.calls = []
        self.cues = []
        self.cancelled = []
        self.closed = False

    def say(self, session_id, text, *, cue='speaking'):
        self.calls.append((session_id, text))
        self.cues.append(cue)

    def cancel(self, session_id):
        self.cancelled.append(session_id)

    def close(self):
        self.closed = True


class SpeechHookTests(unittest.TestCase):
    def table(self, narrator=None, heroes=None):
        speech = FakeSpeech()
        table = Table(narrator or ConversationNarrator(), speech)
        heroes = heroes or ['fighter']
        state = table.new({'players': len(heroes), 'heroes': heroes})
        table.game.roller = lambda: 20
        speech.calls.clear()
        return table, speech, state

    def test_hero_selection_speaks_only_dm_opening_once_without_poll_repeats(self):
        speech = FakeSpeech()
        table = Table(ConversationNarrator(), speech)
        initial_id = table.game.session_id
        state = table.new({'players': 2})
        self.assertEqual(speech.cancelled, [initial_id, state['session_id']])
        state = table.hero(hero_request(state, '1', 'fighter'))
        self.assertEqual(speech.calls, [])
        state = table.hero(hero_request(state, '2', 'wizard'))
        opening = 'Player 1: ' + SCENES[0]
        self.assertEqual(speech.calls, [(state['session_id'], ADVENTURE_WELCOME),
                                        (state['session_id'], opening)])
        self.assertEqual(speech.cues, ['welcome', 'speaking'])
        self.assertIn('Player 1:', opening)
        self.assertNotIn('HP', opening)
        self.assertLessEqual(len(opening.split()), 24)
        self.assertEqual(len(state['messages']), 1)
        self.assertEqual(state['messages'][0]['role'], 'dm')
        self.assertNotRegex(opening.lower(), r'\bnix\b')
        for _ in range(3):
            table.state()
        self.assertEqual(len(speech.calls), 2)

    def test_party_confirmation_speaks_before_heroes_without_repeating_after_selection(self):
        speech = FakeSpeech()
        table = Table(ConversationNarrator(), speech)
        self.assertEqual(speech.calls, [])  # Loading the page is silent.
        state = table.new({'players': 2, 'names': ['Adi', 'Mira'], 'start_intro': True})
        self.assertEqual(state['status'], 'setup')
        self.assertEqual(speech.calls, [(state['session_id'], ADVENTURE_WELCOME),
                                        (state['session_id'], SCENES[0])])
        self.assertEqual(speech.cues, ['welcome', 'speaking'])
        self.assertEqual(speech.cancelled[-1], state['session_id'])
        self.assertEqual(state['action_count'], 0)
        self.assertIsNone(state['last_roll'])
        self.assertFalse(state['timer_started'])
        state = table.hero(hero_request(state, '1', 'fighter'))
        state = table.hero(hero_request(state, '2', 'wizard'))
        self.assertEqual(state['status'], 'active')
        self.assertEqual(len(speech.calls), 2)
        for _ in range(3):
            table.state()
        self.assertEqual(len(speech.calls), 2)
        # A new session may speak its own opening again.
        fresh = table.new({'start_intro': True})
        self.assertNotEqual(fresh['session_id'], state['session_id'])
        self.assertEqual(speech.calls[-1], (fresh['session_id'], SCENES[0]))
        self.assertEqual(len(speech.calls), 4)

    def test_invalid_intro_flag_does_not_reset_game_or_speech(self):
        table, speech, _ = self.table()
        before = table.state()
        cancelled = list(speech.cancelled)
        for value in ('false', 1, [], None):
            with self.subTest(value=value), self.assertRaises(GameError):
                table.new({'start_intro': value})
            self.assertEqual(table.state(), before)
            self.assertEqual(speech.cancelled, cancelled)
            self.assertEqual(speech.calls, [])

    def test_new_adventure_with_selected_heroes_cancels_then_speaks_opening(self):
        table, speech, state = self.table()
        fresh = table.new({'heroes': ['wizard']})
        self.assertNotEqual(fresh['session_id'], state['session_id'])
        self.assertEqual(speech.cancelled[-1], fresh['session_id'])
        self.assertEqual(speech.calls, [(fresh['session_id'], ADVENTURE_WELCOME),
                                        (fresh['session_id'], fresh['messages'][0]['text'])])
        self.assertIn(SCENES[0], speech.calls[1][1])
        self.assertIn('Player 1:', speech.calls[1][1])
        reset = table.new({})
        self.assertEqual(speech.cancelled[-1], reset['session_id'])
        self.assertEqual(len(speech.calls), 2)

    def test_question_speaks_exact_committed_reply_without_rolling(self):
        table, speech, state = self.table()
        reply = table.message(message_request(state))
        self.assertEqual(speech.calls, [(reply['session_id'], reply['messages'][-1]['text'])])
        self.assertEqual(reply['action_count'], 0)
        self.assertIsNone(reply['last_roll'])

    def test_invalid_model_decision_speaks_committed_clarification_not_raw_text(self):
        narrator = ConversationNarrator({'kind': 'invalid', 'text': 'Unvalidated model text', 'source': 'hermes'})
        table, speech, state = self.table(narrator)
        reply = table.message(message_request(state))
        self.assertEqual(speech.calls, [(reply['session_id'], reply['messages'][-1]['text'])])
        self.assertNotIn('Unvalidated model text', speech.calls[0][1])
        self.assertEqual(reply['messages'][-1]['kind'], 'clarify')

    def test_confirmed_roll_speaks_brief_result_and_next_player_scene_without_duplicate_transition(self):
        table, speech, state = self.table(heroes=['fighter', 'wizard'])
        offered = table.suggestion(action(table.game, 'shield'))
        speech.calls.clear()
        reply = table.roll(roll_request(offered))
        expected = '\n\n'.join([
            table.narrator.narrations[0]['fallback_text'],
            'Player 2, it’s your turn. ' + SCENES[0],
        ])
        self.assertEqual(speech.calls, [(reply['session_id'], expected)])
        self.assertEqual(reply['current_player_id'], '2')
        self.assertFalse(any(message['role'] == 'companion' for message in reply['messages']))
        self.assertNotRegex(expected.lower(), r'\bnix\b')
        for message in reply['messages'][len(offered['messages']):]:
            if message['role'] in ('player', 'system'):
                self.assertNotIn(message['text'], expected)
        for _ in range(3):
            table.state()
        self.assertEqual(len(speech.calls), 1)

    def test_named_handoffs_match_chat_and_speech_through_each_rotation(self):
        names = ['Adi', 'Mira', 'Sol', 'Jo', 'Lee']
        for count in range(1, 6):
            with self.subTest(players=count):
                table, speech, _ = self.table(heroes=['fighter'] * count)
                state = table.new({'players': count, 'names': names[:count], 'heroes': ['fighter'] * count})
                table.game.roller = lambda: 20
                for turn in range(count * 2):
                    actor = next(p for p in state['players'] if p['id'] == state['current_player_id'])
                    offered = table.suggestion(action(table.game))
                    speech.calls.clear()
                    state = table.roll(roll_request(offered, actor['id']))
                    dm = [m for m in state['messages'][len(offered['messages']):] if m['role'] == 'dm']
                    following = next(p for p in state['players'] if p['id'] == state['current_player_id'])
                    self.assertEqual(len(dm), 2)
                    self.assertEqual(dm[0]['player_id'], actor['id'])
                    self.assertEqual(dm[1]['player_id'], following['id'])
                    self.assertEqual(dm[1]['text'], f"{following['name']}, it’s your turn. {state['scene']}")
                    self.assertEqual(speech.calls, [(state['session_id'], '\n\n'.join(m['text'] for m in dm))])

    def test_suggested_plan_speaks_check_prompt_and_waits_for_roll(self):
        table, speech, state = self.table()
        offered = table.suggestion(action(table.game, 'shield'))
        self.assertEqual(speech.calls, [(offered['session_id'], offered['messages'][-1]['text'])])
        self.assertIn('Roll D20', speech.calls[0][1])
        self.assertEqual(offered['action_count'], 0)
        self.assertIsNone(offered['last_roll'])
        self.assertEqual(table.narrator.narrations, [])
        table.state()
        self.assertEqual(len(speech.calls), 1)

    def test_hermes_custom_check_prompt_is_spoken_without_rolling(self):
        narrator = ConversationNarrator(check_result())
        table, speech, state = self.table(narrator)
        offered = table.message(message_request(state, 'I imitate the guard captain.'))
        self.assertEqual(speech.calls, [(offered['session_id'], narrator.result['text'])])
        self.assertIsNotNone(offered['pending_check'])
        self.assertIsNone(offered['last_roll'])
        self.assertEqual(offered['action_count'], 0)

    def test_forbidden_lead_handoff_neither_cancels_check_nor_speaks(self):
        table, speech, _ = self.table(heroes=['fighter', 'wizard'])
        offered = table.suggestion(action(table.game, 'shield'))
        speech.calls.clear()
        with self.assertRaises(GameError):
            table.lead({'session_id': offered['session_id'], 'revision': offered['revision'], 'player_id': '2'})
        self.assertEqual(table.state(), offered)
        self.assertEqual(speech.calls, [])
        same = table.lead({'session_id': offered['session_id'], 'revision': offered['revision'], 'player_id': '1'})
        self.assertEqual(same, offered)
        self.assertEqual(speech.calls, [])

    def test_retry_speaks_blocked_location_and_next_lead_once(self):
        for count in range(1, 6):
            with self.subTest(players=count):
                table, speech, _ = self.table(heroes=['fighter', 'rogue', 'wizard', 'fighter', 'rogue'][:count])
                table.game.roller = lambda: 1
                offered = table.suggestion(action(table.game, 'shield'))
                speech.calls.clear()
                reply = table.roll(roll_request(offered))
                messages = reply['messages'][len(offered['messages']):]
                dm_texts = [m['text'] for m in messages if m['role'] == 'dm']
                self.assertEqual(len(dm_texts), 2)
                self.assertEqual(speech.calls, [(reply['session_id'], '\n\n'.join(dm_texts))])
                next_player = 'Player 1' if count == 1 else 'Player 2'
                self.assertTrue(dm_texts[1].startswith(next_player + ', it’s your turn. '))
                self.assertIn('locked', dm_texts[1])
                self.assertNotIn('courtyard', speech.calls[0][1].lower())
                self.assertEqual([p['journey_stage'] for p in reply['players']], [0] * count)
                for _ in range(3):
                    table.state()
                self.assertEqual(len(speech.calls), 1)

    def test_endings_speak_result_and_ending_without_a_next_scene(self):
        for ending, earlier_rolls, last_die in (
                ('retreat', [1, 1], 1),
                ('victory', [20, 20, 20, 20], 20),
                ('escape', [20, 20, 20, 20], 20)):
            with self.subTest(ending=ending):
                table, speech, state = self.table()
                for die in earlier_rolls:
                    table.game.roller = lambda die=die: die
                    resolve(table.game)
                table.game.roller = lambda: last_die
                if ending == 'escape':
                    table.game.secret_revealed = False
                offered = table.suggestion(action(table.game, 'flee' if ending == 'escape' else None))
                speech.calls.clear()
                reply = table.roll(roll_request(offered))
                new_messages = reply['messages'][len(offered['messages']):]
                dm_messages = [m['text'] for m in new_messages if m['role'] == 'dm']
                self.assertEqual(reply['journey']['ending'], ending)
                self.assertEqual(len(dm_messages), 3)
                self.assertEqual(new_messages[-1]['kind'], 'results')
                self.assertIn('Player 1', dm_messages[1])
                self.assertIn('treasure', dm_messages[-1])
                self.assertEqual(speech.calls, [(reply['session_id'], '\n\n'.join(dm_messages[:-1])),
                                                (reply['session_id'], dm_messages[-1])])
                self.assertEqual(speech.cues[-2:], ['speaking', 'victory' if ending == 'victory' else 'speaking'])
                self.assertNotIn('you lead the party', speech.calls[0][1])
                self.assertNotRegex(speech.calls[0][1].lower(), r'\bnix\b')
                self.assertFalse(any(message['role'] == 'companion' for message in reply['messages']))
                for message in new_messages:
                    if message['role'] in ('player', 'system'):
                        self.assertNotIn(message['text'], speech.calls[0][1])

    def test_reset_discards_inflight_interpretation_and_narration_audio(self):
        for operation in ('message', 'action'):
            with self.subTest(operation=operation):
                started, release = threading.Event(), threading.Event()

                class SlowNarrator(ConversationNarrator):
                    def interpret(self, context):
                        started.set()
                        release.wait(3)
                        return {'kind': 'reply', 'text': 'OLD ADVENTURE', 'source': 'hermes'}

                    def narrate(self, context):
                        started.set()
                        release.wait(3)
                        return {'text': 'OLD ADVENTURE', 'source': 'hermes'}

                table, speech, state = self.table(SlowNarrator())
                body = message_request(state) if operation == 'message' else action(table.game)
                errors = []

                def run():
                    try:
                        getattr(table, operation)(body)
                    except Exception as exc:
                        errors.append(exc)

                worker = threading.Thread(target=run)
                worker.start()
                try:
                    self.assertTrue(started.wait(1))
                    fresh = table.new({})
                    self.assertEqual(speech.cancelled[-1], fresh['session_id'])
                finally:
                    release.set()
                    worker.join(3)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(speech.calls, [])

    def test_speaker_error_does_not_break_game_or_reset(self):
        table, speech, state = self.table()
        speech.say = Mock(side_effect=RuntimeError('Speaker disconnected'))
        with self.assertLogs(level='ERROR'):
            reply = table.message(message_request(state))
        self.assertFalse(reply['busy'])
        self.assertEqual(reply['messages'][-1]['source'], 'hermes')
        speech.cancel = Mock(side_effect=RuntimeError('Speaker disconnected'))
        with self.assertLogs(level='ERROR'):
            fresh = table.new({})
        self.assertEqual(fresh['status'], 'setup')

    def test_main_closes_speech_after_shutdown_or_server_bind_failure(self):
        for bind_fails in (False, True):
            with self.subTest(bind_fails=bind_fails):
                speech = FakeSpeech()
                server = Mock()
                server.serve_forever.side_effect = KeyboardInterrupt
                factory = Mock(side_effect=OSError('Port in use')) if bind_fails else Mock(return_value=server)
                with patch('sys.argv', ['app.py']), patch.dict('os.environ', {'DND_SPEECH': '1'}), \
                     patch.dict('sys.modules', {'speech': SimpleNamespace(Speech=lambda: speech)}), \
                     patch('app.ThreadingHTTPServer', factory), patch('app.HermesNarrator', ConversationNarrator):
                    if bind_fails:
                        with self.assertRaises(OSError):
                            main()
                    else:
                        main()
                        server.server_close.assert_called_once()
                self.assertTrue(speech.closed)

    def test_main_sigterm_closes_speech_and_restores_handler(self):
        speech = FakeSpeech()
        server = Mock()
        previous = signal.getsignal(signal.SIGTERM)
        server.serve_forever.side_effect = lambda: signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        with patch('sys.argv', ['app.py']), patch.dict('os.environ', {'DND_SPEECH': '1'}), \
             patch.dict('sys.modules', {'speech': SimpleNamespace(Speech=lambda: speech)}), \
             patch('app.ThreadingHTTPServer', return_value=server), patch('app.HermesNarrator', ConversationNarrator):
            main()
        self.assertTrue(speech.closed)
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        server.server_close.assert_called_once()

    def test_main_keeps_chat_available_when_speech_fails_to_start(self):
        server = Mock()
        server.serve_forever.side_effect = KeyboardInterrupt
        speech_factory = Mock(side_effect=FileNotFoundError('Missing speech Python'))
        previous = signal.getsignal(signal.SIGTERM)
        with patch('sys.argv', ['app.py']), patch.dict('os.environ', {'DND_SPEECH': '1'}), \
             patch.dict('sys.modules', {'speech': SimpleNamespace(Speech=speech_factory)}), \
             patch('app.ThreadingHTTPServer', return_value=server), patch('app.HermesNarrator', ConversationNarrator), \
             self.assertLogs(level='ERROR'):
            main()
        server.serve_forever.assert_called_once()
        server.server_close.assert_called_once()
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_main_can_disable_speech(self):
        server = Mock()
        server.serve_forever.side_effect = KeyboardInterrupt
        speech_factory = Mock()
        with patch('sys.argv', ['app.py']), patch.dict('os.environ', {'DND_SPEECH': '0'}), \
             patch.dict('sys.modules', {'speech': SimpleNamespace(Speech=speech_factory)}), \
             patch('app.ThreadingHTTPServer', return_value=server), patch('app.HermesNarrator', ConversationNarrator):
            main()
        speech_factory.assert_not_called()
        server.server_close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
