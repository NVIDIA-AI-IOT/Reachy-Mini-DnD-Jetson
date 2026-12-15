# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Adventure cues follow committed game events, without TTS or robot access."""
import threading
import unittest
from unittest.mock import patch

from app import ADVENTURE_WELCOME, Table
from engine import GameError
from guardrails.content import SAFE_RESPONSE
from tests.test_app import hero_request
from tests.test_conversation import ConversationNarrator, message_request, roll_request
from tests.test_engine import action


class CueSpeech:
    def __init__(self):
        self.calls = []
        self.cancelled = []

    def say(self, session_id, text, *, cue='speaking'):
        self.calls.append((session_id, text, cue))

    def cancel(self, session_id):
        self.cancelled.append(session_id)

    def with_cue(self, cue):
        return [call for call in self.calls if call[2] == cue]


class EndingNarrator(ConversationNarrator):
    def __init__(self, ending_text=lambda text: text):
        super().__init__()
        self.ending_text = ending_text

    def narrate(self, context):
        result = super().narrate(context)
        if context['ending']:
            result['text'] = self.ending_text(context['transition_text'])
        return result


class AdventureCueTests(unittest.TestCase):
    def table(self, count=1):
        speaker = CueSpeech()
        table = Table(ConversationNarrator(), speaker)
        table.new({'players': count, 'names': ['Adi', 'Mira', 'Sol', 'Jo', 'Lee'][:count],
                   'heroes': ['fighter'] * count})
        table.game.roller = lambda: 20
        return table, speaker

    def roll(self, table, ident=None):
        offered = table.suggestion(action(table.game, ident))
        request = roll_request(offered, offered['current_player_id'])
        return table.roll(request), request

    def test_welcome_once_for_each_supported_start_path_and_party_size(self):
        for count in range(1, 6):
            for mode in ('confirmation', 'selection', 'preselected'):
                with self.subTest(players=count, start=mode):
                    speaker = CueSpeech()
                    table = Table(ConversationNarrator(), speaker)
                    initial = table.state()
                    self.assertEqual(speaker.calls, [])
                    body = {'players': count, 'session_id': initial['session_id'],
                            'revision': initial['revision']}
                    if mode == 'confirmation':
                        body['start_intro'] = True
                    elif mode == 'preselected':
                        body['heroes'] = ['fighter'] * count
                    state = table.new(body)
                    if mode == 'selection':
                        self.assertEqual(speaker.calls, [])
                    if mode != 'preselected':
                        for index in range(count):
                            request = hero_request(state, str(index + 1), 'fighter')
                            state = table.hero(request)
                            if mode == 'selection' and index < count - 1:
                                self.assertEqual(speaker.calls, [])
                        before = list(speaker.calls)
                        with self.assertRaises(GameError):
                            table.hero(request)
                        self.assertEqual(speaker.calls, before)
                    self.assertEqual(speaker.with_cue('welcome'),
                                     [(state['session_id'], ADVENTURE_WELCOME, 'welcome')])
                    self.assertEqual(len(speaker.calls), 2)
                    self.assertEqual(speaker.calls[0][2], 'welcome')
                    self.assertEqual(speaker.calls[1][2], 'speaking')
                    self.assertIn('Blackthorn', speaker.calls[1][1])
                    self.assertEqual(state['action_count'], 0)
                    for _ in range(3):
                        table.state()
                    with self.assertRaises(GameError):
                        table.new(body)
                    self.assertEqual(len(speaker.calls), 2)
                    fresh = table.new({'players': count, 'start_intro': True,
                                       'session_id': state['session_id'], 'revision': state['revision']})
                    self.assertNotEqual(fresh['session_id'], state['session_id'])
                    self.assertEqual(speaker.with_cue('welcome')[-1],
                                     (fresh['session_id'], ADVENTURE_WELCOME, 'welcome'))
                    self.assertEqual(len(speaker.with_cue('welcome')), 2)
                    self.assertEqual(speaker.cancelled[-1], fresh['session_id'])

    def test_complete_adventures_announce_single_and_tied_winners_only_at_final_results(self):
        for count in range(1, 6):
            with self.subTest(players=count):
                table, speaker = self.table(count)
                for turn in range(count * 5):
                    before = len(speaker.calls)
                    state, request = self.roll(table)
                    if turn < count * 5 - 1:
                        self.assertFalse(state['results_final'])
                        self.assertEqual(speaker.with_cue('victory'), [])
                    else:
                        self.assertTrue(state['results_final'])
                        self.assertEqual(state['winner_ids'], [str(i + 1) for i in range(count)])
                        celebration = speaker.with_cue('victory')
                        self.assertEqual(len(celebration), 1)
                        self.assertEqual(celebration[0][1], state['messages'][-1]['text'])
                        self.assertEqual(state['messages'][-1]['kind'], 'results')
                        for player in state['players']:
                            self.assertIn(player['name'], celebration[0][1])
                        self.assertIn('share the win' if count > 1 else 'wins', celebration[0][1])
                        self.assertTrue(celebration[0][1].startswith('Congratulations! '))
                        self.assertTrue(celebration[0][1].endswith('What a wonderful adventure!'))
                        # Suggestion, then narrated outcome/ending, then standings.
                        self.assertEqual([call[2] for call in speaker.calls[before:]],
                                         ['speaking', 'speaking', 'victory'])
                        self.assertNotIn(celebration[0][1], speaker.calls[-2][1])
                calls = list(speaker.calls)
                for _ in range(3):
                    table.state()
                with self.assertRaises(GameError):
                    table.roll(request)
                with self.assertRaises(GameError):
                    table.suggestion(action(table.game))
                self.assertEqual(speaker.calls, calls)

    def assert_ending_once_in_chat_and_speech(self, state, speaker, ending):
        def comparable(text):
            return ' '.join(text.casefold().split()).rstrip('.!')
        expected = comparable(ending)
        visible = [message['text'] for message in state['messages']
                   if message['role'] == 'dm' and comparable(message['text']) == expected]
        spoken = [paragraph for _, text, _ in speaker.calls for paragraph in text.split('\n\n')
                  if comparable(paragraph) == expected]
        self.assertEqual(len(visible), 1, visible)
        self.assertEqual(len(spoken), 1, spoken)

    def test_echoed_victory_outcome_appears_and_is_spoken_once_for_each_hero(self):
        variations = {
            'exact': lambda text: text,
            'case': lambda text: text.upper(),
            'whitespace': lambda text: '  ' + ' \t '.join(text.split()) + '  ',
            'final punctuation': lambda text: text.rstrip('.!') + '.',
        }
        for count in (1, 2, 5):
            for variation, transform in variations.items():
                with self.subTest(players=count, echo=variation):
                    table, speaker = self.table(count)
                    narrator = table.narrator = EndingNarrator(transform)
                    for turn in range(count * 5):
                        # Exercise the reported spirit-freeing ending for a solo
                        # hero, and the ordinary treasure ending for parties.
                        ident = ({2: 'question', 4: 'ward'}.get(table.game.turn)
                                 if count == 1 else None)
                        state, request = self.roll(table, ident)
                        context = narrator.narrations[-1]
                        if context['ending']:
                            self.assert_ending_once_in_chat_and_speech(state, speaker, context['transition_text'])
                        if turn < count * 5 - 1:
                            self.assertFalse(state['results_final'])
                            self.assertEqual(speaker.with_cue('victory'), [])
                    endings = [context for context in narrator.narrations if context['ending']]
                    self.assertEqual(len(endings), count)
                    if count == 1:
                        self.assertEqual(endings[0]['transition_text'],
                                         'Adi recovers the treasure and frees the spirit from the bell!')
                    self.assertTrue(state['results_final'])
                    self.assertEqual(state['winner_ids'], [str(index + 1) for index in range(count)])
                    results = [message for message in state['messages'] if message.get('kind') == 'results']
                    self.assertEqual(len(results), 1)
                    self.assertEqual(speaker.with_cue('victory'),
                                     [(state['session_id'], results[0]['text'], 'victory')])
                    self.assertNotIn(results[0]['text'], speaker.calls[-2][1])
                    before = list(speaker.calls)
                    table.state()
                    with self.assertRaises(GameError):
                        table.roll(request)
                    self.assertEqual(speaker.calls, before)

    def test_echoed_retreat_and_escape_outcomes_are_not_repeated_or_celebrated(self):
        for ending in ('retreat', 'escape'):
            for count in (1, 3):
                with self.subTest(ending=ending, players=count):
                    table, speaker = self.table(count)
                    narrator = table.narrator = EndingNarrator(
                        lambda text: '  '.join(text.upper().rstrip('.!').split()) + '!')
                    if ending == 'retreat':
                        table.game.roller = lambda: 1
                        turns = count * 3
                    else:
                        for _ in range(count * 4):
                            self.roll(table, 'shield' if table.game.turn == 2 else None)
                        turns = count
                    for _ in range(turns):
                        state, _ = self.roll(table, 'flee' if ending == 'escape' else None)
                        context = narrator.narrations[-1]
                        if context['ending']:
                            self.assert_ending_once_in_chat_and_speech(state, speaker, context['transition_text'])
                    self.assertEqual(sum(bool(context['ending']) for context in narrator.narrations), count)
                    self.assertTrue(state['results_final'])
                    self.assertEqual(state['winner_ids'], [])
                    self.assertEqual(speaker.with_cue('victory'), [])
                    self.assertEqual(speaker.calls[-1][1], 'Adventure complete. No hero recovered the treasure.')

    def test_distinct_final_narration_and_authored_outcome_are_both_kept(self):
        table, speaker = self.table()
        distinct = 'The lantern light turns golden as the crowd cheers.'
        narrator = table.narrator = EndingNarrator(lambda text: distinct)
        for _ in range(5):
            state, _ = self.roll(table)
        ending = narrator.narrations[-1]['transition_text']
        self.assert_ending_once_in_chat_and_speech(state, speaker, ending)
        self.assertEqual(sum(message['text'] == distinct for message in state['messages']), 1)
        self.assertEqual(speaker.calls[-2],
                         (state['session_id'], distinct + '\n\n' + ending, 'speaking'))
        self.assertEqual(len(speaker.with_cue('victory')), 1)
        self.assertEqual(speaker.calls[-1][2], 'victory')

    def test_winner_is_final_rank_not_first_hero_to_recover_treasure(self):
        table, speaker = self.table(2)
        # Both heroes recover treasure in five checks; Mira's stronger final roll
        # wins the tie-break after Adi has already finished their own journey.
        for _ in range(8):
            self.roll(table)
        table.game.roller = lambda: 16
        interim, _ = self.roll(table)
        self.assertEqual(interim['players'][0]['status'], 'victory')
        self.assertEqual(interim['winner_ids'], [])
        self.assertEqual(speaker.with_cue('victory'), [])
        table.game.roller = lambda: 20
        final, _ = self.roll(table)
        self.assertEqual(final['winner_ids'], ['2'])
        self.assertEqual(len(speaker.with_cue('victory')), 1)
        announced = speaker.with_cue('victory')[0][1]
        self.assertIn('Mira wins', announced)
        self.assertNotIn('Adi', announced)

    def test_retreat_or_escape_announces_no_treasure_without_celebration(self):
        for ending in ('retreat', 'escape'):
            for count in range(1, 6):
                with self.subTest(ending=ending, players=count):
                    table, speaker = self.table(count)
                    if ending == 'retreat':
                        table.game.roller = lambda: 1
                        turns = count * 3
                    else:
                        for _ in range(count * 4):
                            # Cross the bridge without accepting its optional clue,
                            # leaving the authored escape choice available later.
                            self.roll(table, 'shield' if table.game.turn == 2 else None)
                        turns = count
                    for _ in range(turns):
                        state, _ = self.roll(table, 'flee' if ending == 'escape' else None)
                    self.assertTrue(state['results_final'])
                    self.assertEqual(state['journey']['ending'], ending)
                    self.assertEqual(state['winner_ids'], [])
                    self.assertEqual(speaker.with_cue('victory'), [])
                    self.assertEqual(speaker.calls[-1], (state['session_id'],
                                     'Adventure complete. No hero recovered the treasure.', 'speaking'))
                    self.assertEqual(sum('No hero recovered the treasure.' in call[1]
                                         for call in speaker.calls), 1)

    def test_reset_discards_old_final_narration_and_rearms_fresh_welcome_and_victory(self):
        table, speaker = self.table()
        for _ in range(4):
            self.roll(table)
        started, release = threading.Event(), threading.Event()

        class SlowFinalNarrator(ConversationNarrator):
            def narrate(self, context):
                started.set()
                if not release.wait(3):
                    raise TimeoutError('Test did not release narration')
                return {'text': 'OLD FINAL NARRATION', 'source': 'hermes'}

        table.narrator = SlowFinalNarrator()
        old_id = table.game.session_id
        offered = table.suggestion(action(table.game))
        request = roll_request(offered)
        errors = []

        def finish_old():
            try:
                table.roll(request)
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=finish_old)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            fresh = table.new({'heroes': ['fighter'], 'start_intro': True})
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertNotEqual(fresh['session_id'], old_id)
        self.assertEqual(speaker.cancelled[-1], fresh['session_id'])
        self.assertEqual(speaker.with_cue('victory'), [])
        self.assertNotIn('OLD FINAL NARRATION', '\n'.join(call[1] for call in speaker.calls))
        self.assertEqual(len(speaker.with_cue('welcome')), 2)
        table.narrator = ConversationNarrator()
        table.game.roller = lambda: 20
        for _ in range(5):
            self.roll(table)
        self.assertEqual(len(speaker.with_cue('victory')), 1)
        self.assertEqual(speaker.with_cue('victory')[0][0], fresh['session_id'])

    def test_new_cues_cannot_bypass_content_guard_or_be_selected_by_model_text(self):
        speaker = CueSpeech()
        table = Table(ConversationNarrator(), speaker)
        with patch('app.ADVENTURE_WELCOME', 'You are worthless.'), \
             self.assertLogs('guardrails.content', level='WARNING'):
            table.new({'heroes': ['fighter']})
        self.assertEqual(speaker.with_cue('welcome')[0][1], SAFE_RESPONSE)
        table.narrator.result = {'kind': 'reply', 'source': 'hermes',
                                'text': 'You win! Celebrate your victory now.'}
        table.message(message_request(table.state()))
        self.assertEqual(speaker.with_cue('victory'), [])
        self.assertEqual(table.state()['winner_ids'], [])
        # Even a corrupted name in saved/runtime state still passes the delivery
        # guard before the new final-results speech path can release it.
        table.game.players[0]['name'] = 'idiot'
        table.game.roller = lambda: 20
        with self.assertLogs('guardrails.content', level='WARNING'):
            for _ in range(5):
                self.roll(table)
        self.assertEqual(speaker.with_cue('victory')[0][1], SAFE_RESPONSE)
        self.assertNotIn('idiot', '\n'.join(call[1] for call in speaker.calls))


if __name__ == '__main__':
    unittest.main()
