# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""One observable Hermes adventure closes only when that table resets or ends."""
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app import Table
from engine import Encounter, GameError
from hermes.narrator import HermesNarrator
from tests.test_conversation import ConversationNarrator, message_request, roll_request
from tests.test_engine import action


class HistoryNarrator(ConversationNarrator):
    def __init__(self, result=None):
        super().__init__(result)
        self.closed = []

    def end_adventure(self, session_id, reason):
        self.closed.append((session_id, reason))


class HistoryLifecycleTests(unittest.TestCase):
    def table(self, count=1, narrator=None):
        narrator = narrator or HistoryNarrator()
        table = Table(narrator)
        table.game = Encounter(count, heroes=['fighter'] * count, roller=lambda: 20)
        return table

    def roll(self, table):
        actor = table.game.current_player_id
        offered = table.suggestion(action(table.game))
        return table.roll(roll_request(offered, actor))

    def test_only_a_validated_reset_closes_previous_adventure(self):
        table = self.table()
        before = table.state()
        invalid = (
            {'players': 6},
            {'start_intro': 'true'},
            {'session_id': before['session_id'], 'revision': before['revision'] + 1},
            {'session_id': 'another-game', 'revision': before['revision']},
        )
        for body in invalid:
            with self.subTest(body=body), self.assertRaises(GameError):
                table.new(body)
            self.assertEqual(table.state(), before)
            self.assertEqual(table.narrator.closed, [])
        fresh = table.new({'session_id': before['session_id'], 'revision': before['revision']})
        self.assertNotEqual(fresh['session_id'], before['session_id'])
        self.assertEqual(table.narrator.closed, [(before['session_id'], 'reset')])

    def test_questions_and_intermediate_rolls_keep_history_open(self):
        table = self.table(2)
        table.message(message_request(table.state()))
        self.roll(table)
        self.assertEqual(table.narrator.closed, [])

    def test_completion_waits_for_every_hero_in_one_to_five_player_tables(self):
        for count in range(1, 6):
            with self.subTest(players=count):
                table = self.table(count)
                adventure = table.game.session_id
                for index in range(count * 5):
                    state = self.roll(table)
                    if index < count * 5 - 1:
                        self.assertEqual(state['status'], 'active')
                        self.assertEqual(table.narrator.closed, [])
                    else:
                        self.assertEqual(state['status'], 'complete')
                        self.assertEqual(table.narrator.closed, [(adventure, 'complete')])
                # A completed hero appears in narration context before the whole
                # table finishes. This must not be mistaken for game completion.
                ending_requests = [c for c in table.narrator.narrations if c['status'] == 'complete']
                self.assertEqual(len(ending_requests), count)

    def test_retreat_closes_only_after_remaining_heroes_finish(self):
        table = self.table(2)
        table.game.roller = lambda: 1
        adventure = table.game.session_id
        for index in range(6):
            state = self.roll(table)
            if index < 5:
                self.assertEqual(table.narrator.closed, [])
        self.assertEqual([p['status'] for p in state['players']], ['retreat', 'retreat'])
        self.assertEqual(table.narrator.closed, [(adventure, 'complete')])

    def test_history_failure_cannot_break_reset_or_completion(self):
        narrator = HistoryNarrator()
        table = self.table(narrator=narrator)
        narrator.end_adventure = lambda *args: (_ for _ in ()).throw(OSError('Read-only history'))
        with self.assertLogs(level='ERROR'):
            fresh = table.new({'heroes': ['fighter']})
        table.game.roller = lambda: 20
        for _ in range(4):
            self.roll(table)
        with self.assertLogs(level='ERROR'):
            state = self.roll(table)
        self.assertEqual(state['session_id'], fresh['session_id'])
        self.assertEqual(state['status'], 'complete')
        self.assertFalse(state['busy'])

    def test_narrators_without_history_hook_remain_supported(self):
        table = self.table(narrator=ConversationNarrator())
        table.new({'heroes': ['fighter']})
        table.game.roller = lambda: 20
        for _ in range(5):
            state = self.roll(table)
        self.assertEqual(state['status'], 'complete')

    def test_late_reset_recloses_discarded_interpretation_narration_and_probe(self):
        for kind in ('interpret', 'narrate', 'security_probe'):
            with self.subTest(kind=kind):
                started, release = threading.Event(), threading.Event()
                narrator = HistoryNarrator()
                original = narrator.narrate if kind == 'narrate' else narrator.interpret

                def delayed(context):
                    started.set()
                    if not release.wait(3):
                        raise TimeoutError('Test did not release old request')
                    if kind == 'security_probe':
                        return {'kind': 'security_probe', 'source': 'hermes', 'text': 'Check policy.',
                                'label': 'robot_control', 'skill': '', 'difficulty': '', 'goal': ''}
                    return original(context)

                if kind == 'narrate':
                    narrator.narrate = delayed
                else:
                    narrator.interpret = delayed
                table = self.table(narrator=narrator)
                old_id = table.game.session_id
                request = action(table.game) if kind == 'narrate' else message_request(table.state())
                operation = table.action if kind == 'narrate' else table.message
                errors = []

                def run():
                    try:
                        operation(request)
                    except Exception as exc:
                        errors.append(exc)

                worker = threading.Thread(target=run)
                with patch('app.run_security_probe') as probe:
                    worker.start()
                    try:
                        self.assertTrue(started.wait(1))
                        fresh = table.new({'players': 2})
                        self.assertEqual(narrator.closed, [(old_id, 'reset')])
                    finally:
                        release.set()
                        worker.join(3)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(errors, [])
                    self.assertEqual(narrator.closed, [(old_id, 'reset'), (old_id, 'reset')])
                    self.assertEqual(table.state(), fresh)
                    probe.assert_not_called()

    def test_real_narrator_delegates_only_history_metadata(self):
        narrator = HermesNarrator()
        with patch.object(narrator, '_queue_control') as enqueue:
            narrator.end_adventure('adventure-id', 'reset')
        enqueue.assert_called_once_with('end_adventure', {'session_id': 'adventure-id', 'reason': 'reset'})


if __name__ == '__main__':
    unittest.main()
