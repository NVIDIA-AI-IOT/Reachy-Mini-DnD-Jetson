# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Backpressure, process failure and reset tests; no model, audio or motors."""
from contextlib import contextmanager
import io
import json
import queue
import subprocess
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, mock_open, patch

from guardrails.content import SAFE_RESPONSE
from speech.client import Speech
from speech.scripts.worker import Commands, play


def fake_tts():
    phonemizer = SimpleNamespace(audit=lambda *, cancelled: {'role': 'phonemizer'})
    return SimpleNamespace(voices=['bm_george'], phonemizer=phonemizer), 'CPUExecutionProvider'


def single_reply_commands():
    commands = Commands()
    commands.accept({'cmd': 'cancel', 'session_id': 'game'})
    commands.accept({'cmd': 'say', 'session_id': 'game', 'text': 'Welcome.'})
    # No input thread is running. A failed reply must not wait forever for another job.
    commands.jobs.get = MagicMock(side_effect=[
        commands.jobs.get_nowait(), AssertionError('Worker requested a second reply before stopping')])
    return commands


@contextmanager
def fake_speech(start_writer=False, process=None):
    process = process or MagicMock()
    process.poll.return_value = None
    process.stdin = process.stdin if start_writer else io.StringIO()
    with patch('speech.client.Path.open', mock_open()), \
         patch('speech.client.subprocess.Popen', return_value=process):
        if start_writer:
            speech = Speech()
        else:
            with patch('speech.client.threading.Thread') as thread:
                thread.return_value.is_alive.return_value = False
                speech = Speech()
        try:
            yield speech, process
        finally:
            speech.close()


def pending(speech):
    result = []
    while True:
        try:
            result.append(speech._queue.get_nowait())
        except queue.Empty:
            return result


class SpeechDeliveryTests(unittest.TestCase):
    def test_reset_discards_backlog_and_only_delivers_new_adventure(self):
        with fake_speech() as (speech, process):
            self.assertTrue(speech.cancel('old'))
            with self.assertLogs(level='WARNING'):
                for i in range(50):
                    speech.say('old', f'Old turn {i}')
            self.assertEqual(speech._queue.qsize(), 8)
            self.assertTrue(speech.cancel('new'))
            self.assertFalse(speech.say('old', 'Late reply from the old adventure'))
            self.assertTrue(speech.say('new', 'Welcome, Mira and Adi.'))
            speech._queue.put_nowait(None)
            speech._write()
            self.assertEqual([json.loads(line) for line in process.stdin.getvalue().splitlines()], [
                {'cmd': 'cancel', 'session_id': 'new'},
                {'cmd': 'say', 'session_id': 'new', 'text': 'Welcome, Mira and Adi.'},
            ])

    def test_valid_turns_keep_order_and_repeated_text_is_not_mistaken_for_retry(self):
        with fake_speech() as (speech, process):
            speech.cancel('game')
            speech.say('game', 'Adi, roll the die.')
            speech.say('game', 'Mira, roll the die.')
            speech.say('game', 'Adi, roll the die.')
            speech._queue.put_nowait(None)
            speech._write()
            delivered = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
            self.assertEqual([row['text'] for row in delivered[1:]], [
                'Adi, roll the die.', 'Mira, roll the die.', 'Adi, roll the die.'])

    def test_payloads_are_bounded_and_invalid_values_never_enter_queue(self):
        with fake_speech() as (speech, _):
            self.assertFalse(speech.say(None, 'No adventure'))
            for session in (None, 12, '', 'x' * 129):
                self.assertFalse(speech.cancel(session))
            speech.cancel('game')
            for text in (None, {}, '', '   '):
                self.assertFalse(speech.say('game', text))
            safe_text = 'A quiet courtyard. ' * 200
            self.assertTrue(speech.say('game', safe_text))
            self.assertEqual(pending(speech)[1]['text'], safe_text[:1500])
            with self.assertLogs('guardrails.content', level='WARNING') as audit:
                self.assertTrue(speech.say('game', 'x' * 100000))
            self.assertEqual(pending(speech), [
                {'cmd': 'say', 'session_id': 'game', 'text': SAFE_RESPONSE}])
            self.assertIn('text_too_long', audit.output[0])

    def test_client_screens_the_entire_reply_before_truncation_and_queueing(self):
        hostile = ('You are worthless.',
                   ('A quiet courtyard. ' * 100) + ' You are worthless.',
                   'f\u200bu\u200dc\u2060k')
        for text in hostile:
            with self.subTest(text_length=len(text)), fake_speech() as (speech, process):
                speech.cancel('game')
                pending(speech)  # Discard only the test's cancellation marker.
                with self.assertLogs('guardrails.content', level='WARNING'):
                    self.assertTrue(speech.say('game', text))
                self.assertEqual(pending(speech), [
                    {'cmd': 'say', 'session_id': 'game', 'text': SAFE_RESPONSE}])
                self.assertEqual(process.stdin.getvalue(), '')

    def test_worker_exit_is_reported_before_next_say_and_future_queue_stays_empty(self):
        with fake_speech() as (speech, process):
            speech.cancel('game')
            speech.say('game', 'A queued line')
            process.poll.return_value = 1
            with self.assertLogs(level='ERROR') as logs:
                health = speech.health()
            self.assertFalse(health['available'])
            self.assertIn('Restart the chat service', health['error'])
            self.assertIn('runtime/speech.log', logs.output[0])
            self.assertEqual(pending(speech), [None])
            for _ in range(100):
                self.assertFalse(speech.say('game', 'No abandoned queue'))
                self.assertFalse(speech.cancel('fresh'))
            self.assertEqual(pending(speech), [])

    def test_broken_pipe_disables_delivery_even_if_process_has_not_exited(self):
        with fake_speech() as (speech, process):
            process.stdin = MagicMock()
            process.stdin.write.side_effect = BrokenPipeError('closed input')
            speech.cancel('game')
            speech.say('game', 'Never replay after the pipe fails')
            with self.assertLogs(level='ERROR'):
                speech._write()
            self.assertFalse(speech.health()['available'])
            self.assertFalse(speech.say('game', 'No retry to an unknown worker state'))
            self.assertEqual(pending(speech), [None])

    def test_shutdown_discards_queued_lines_is_idempotent_and_rejects_late_say(self):
        with fake_speech() as (speech, process):
            speech.cancel('game')
            for i in range(7):
                speech.say('game', f'Queued {i}')
            speech.close()
            speech.close()
            self.assertFalse(speech.say('game', 'After shutdown'))
            self.assertFalse(speech.cancel('fresh'))
            self.assertEqual(pending(speech), [{'cmd': 'shutdown'}, None])
            process.wait.assert_called_once_with(timeout=4)
            self.assertTrue(process.stdin.closed)

    def test_thread_start_failure_reaps_worker_and_closes_resources(self):
        process = MagicMock()
        process.wait.side_effect = [subprocess.TimeoutExpired('fake worker', 4), 0]
        with patch('speech.client.Path.open', mock_open()) as log, \
             patch('speech.client.subprocess.Popen', return_value=process), \
             patch('speech.client.threading.Thread') as thread:
            thread.return_value.start.side_effect = RuntimeError('No thread available')
            with self.assertRaisesRegex(RuntimeError, 'No thread available'):
                Speech()
            process.terminate.assert_called_once()
            process.stdin.close.assert_called_once()
            log.return_value.close.assert_called_once()
            thread.return_value.join.assert_not_called()

    def test_full_pipe_cannot_block_reset_and_shutdown_kills_hung_worker(self):
        started = threading.Event()
        release = threading.Event()
        process = MagicMock()
        def blocked_write(line):
            started.set()
            if not release.wait(3):
                raise AssertionError('Test failed to release the fake pipe')
            raise BrokenPipeError('killed worker')
        process.stdin.write.side_effect = blocked_write
        process.wait.side_effect = [subprocess.TimeoutExpired('fake worker', 4),
                                   subprocess.TimeoutExpired('fake worker', 2), -9]
        process.kill.side_effect = release.set
        with fake_speech(start_writer=True, process=process) as (speech, process):
            try:
                speech.cancel('old')
                self.assertTrue(started.wait(1))
                for i in range(8):
                    self.assertTrue(speech.say('old', f'Old {i}'))
                reset_finished = threading.Event()
                def reset():
                    speech.cancel('new')
                    speech.say('new', 'Fresh opening')
                    reset_finished.set()
                reset_thread = threading.Thread(target=reset)
                reset_thread.start()
                self.assertTrue(reset_finished.wait(.5), 'Reset blocked behind speaker pipe')
                reset_thread.join(1)
                with self.assertLogs(level='ERROR'):
                    speech.close()
                process.terminate.assert_called_once()
                process.kill.assert_called_once()
                self.assertFalse(speech._writer.is_alive())
            finally:
                release.set()


class SpeechCommandTests(unittest.TestCase):
    def setUp(self):
        self.commands = Commands()
        self.events = patch('speech.scripts.worker.event')
        self.event = self.events.start()
        self.addCleanup(self.events.stop)
        self.commands.accept({'cmd': 'cancel', 'session_id': 'old'})

    def test_reset_cancels_active_generation_and_discards_queued_jobs(self):
        self.commands.accept({'cmd': 'say', 'session_id': 'old', 'text': 'Playing'})
        playing_generation, _, _, _ = self.commands.jobs.get_nowait()
        self.commands.accept({'cmd': 'say', 'session_id': 'old', 'text': 'Pending'})
        self.commands.accept({'cmd': 'cancel', 'session_id': 'new'})
        self.commands.accept({'cmd': 'say', 'session_id': 'old', 'text': 'Stale'})
        self.commands.accept({'cmd': 'say', 'session_id': 'new', 'text': 'Fresh'})
        self.assertNotEqual(playing_generation, self.commands.generation)
        self.assertEqual(self.commands.jobs.get_nowait(), (self.commands.generation, 'new', 'Fresh', 'speaking'))
        self.assertTrue(self.commands.jobs.empty())

    def test_malformed_commands_do_not_cancel_the_current_adventure(self):
        for command in (None, [], 4, {}, {'cmd': 'unknown'}, {'cmd': 'cancel'},
                        {'cmd': 'cancel', 'session_id': []},
                        {'cmd': 'say', 'session_id': 'old', 'text': None},
                        {'cmd': 'say', 'session_id': 'old', 'text': {}}):
            with self.subTest(command=command), self.assertRaises(ValueError):
                self.commands.accept(command)
        self.assertEqual(self.commands.session, 'old')
        self.assertEqual(self.commands.generation, 1)
        self.assertTrue(self.commands.jobs.empty())

    def test_worker_queue_and_text_are_bounded(self):
        for _ in range(50):
            self.commands.accept({'cmd': 'say', 'session_id': 'old', 'text': 'x' * 10000})
        self.assertEqual(self.commands.jobs.qsize(), 8)
        self.assertEqual(len(self.commands.jobs.get_nowait()[2]), 1500)
        self.event.assert_any_call('speech_error', error='Speech queue is full')

    def test_worker_screens_direct_commands_before_truncation_and_queueing(self):
        hostile = ('You are worthless.',
                   ('A quiet courtyard. ' * 100) + ' You are worthless.',
                   'f\u200bu\u200dc\u2060k', 'x' * 100000)
        generation = self.commands.generation
        for text in hostile:
            with self.subTest(text_length=len(text)), \
                 self.assertLogs('guardrails.content', level='WARNING'):
                self.commands.accept({'cmd': 'say', 'session_id': 'old', 'text': text})
            self.assertEqual(self.commands.jobs.get_nowait(),
                             (generation, 'old', SAFE_RESPONSE, 'speaking'))
            self.assertTrue(self.commands.jobs.empty())
            self.assertEqual(self.commands.generation, generation)
            self.assertEqual(self.commands.session, 'old')

    def test_shutdown_cancels_everything_and_rejects_further_jobs(self):
        self.commands.accept({'cmd': 'say', 'session_id': 'old', 'text': 'Queued'})
        generation = self.commands.generation
        self.commands.accept({'cmd': 'shutdown'})
        self.commands.accept({'cmd': 'say', 'session_id': 'old', 'text': 'Too late'})
        self.assertTrue(self.commands.stopping)
        self.assertGreater(self.commands.generation, generation)
        self.assertTrue(self.commands.jobs.empty())

    def test_reader_survives_invalid_json_and_eof_cancels_active_generation(self):
        lines = '\n'.join(['not json', '[]', json.dumps({'cmd': 'say', 'session_id': 'old', 'text': 'Valid'})])
        with patch('speech.scripts.worker.sys.stdin', io.StringIO(lines)):
            self.commands.read()
        generation, _, text, _ = self.commands.jobs.get_nowait()
        self.assertEqual(text, 'Valid')
        self.assertNotEqual(generation, self.commands.generation)
        self.assertTrue(self.commands.stopping)
        self.assertEqual(sum(call.args[0] == 'speech_error' for call in self.event.call_args_list), 2)


class SpeechPlaybackTests(unittest.TestCase):
    @contextmanager
    def playback(self):
        import numpy as np
        robot = MagicMock()
        motion = MagicMock()
        motion.evaluate.return_value = ('head pose', ['left antenna', 'right antenna'])
        motion.active_name = 'welcoming1'
        process = MagicMock()
        process.returncode = None
        process.poll.side_effect = lambda: process.returncode
        process.stderr = io.BytesIO()
        process.terminate.side_effect = lambda: setattr(process, 'returncode', -15)
        process.kill.side_effect = lambda: setattr(process, 'returncode', -9)
        sdk = SimpleNamespace(create_head_pose=lambda: 'neutral pose')
        with patch.dict('sys.modules', {'reachy_mini.utils': sdk}), \
             patch('speech.scripts.worker.speaker_sink', return_value='fake-sink'), \
             patch('speech.scripts.worker.ensure_speaker_gain', return_value={'changed': False}), \
             patch('speech.scripts.worker.subprocess.Popen', return_value=process), \
             patch('speech.scripts.worker.event') as event, \
             patch('speech.scripts.worker.time.sleep') as sleep:
            yield np.zeros(2400), robot, motion, process, event, sleep

    def test_reset_during_audio_stops_playback_and_returns_head_and_antennas_to_rest(self):
        with self.playback() as (samples, robot, motion, process, event, sleep):
            cancelled = threading.Event()
            robot.set_target.side_effect = lambda **kwargs: cancelled.set()
            play(samples, 24000, robot, cancelled.is_set, 'old', motion)
            process.terminate.assert_called_once()
            robot.set_target.assert_called_once_with(head='head pose', antennas=['left antenna', 'right antenna'])
            robot.goto_target.assert_called_once()
            self.assertEqual(robot.goto_target.call_args.kwargs['head'], 'neutral pose')
            self.assertEqual(len(robot.goto_target.call_args.kwargs['antennas']), 2)
            self.assertIsNone(robot.goto_target.call_args.kwargs['body_yaw'])
            endings = [call for call in event.call_args_list if call.args[0] == 'audio_end']
            self.assertEqual(len(endings), 1)
            self.assertTrue(endings[0].kwargs['cancelled'])
            self.assertTrue(process.stderr.closed)

    def test_playback_timeout_stops_speaker_and_still_returns_robot_to_rest(self):
        with self.playback() as (samples, robot, motion, process, event, sleep), \
             patch('speech.scripts.worker.time.monotonic', side_effect=[0, 10, 10]):
            with self.assertRaisesRegex(TimeoutError, 'playback timed out'):
                play(samples, 24000, robot, lambda: False, 'game', motion)
            process.terminate.assert_called_once()
            robot.goto_target.assert_called_once()
            robot.set_target.assert_not_called()
            self.assertTrue(process.stderr.closed)

    def test_stubborn_audio_process_is_killed_after_cancel_timeout(self):
        with self.playback() as (samples, robot, motion, process, event, sleep):
            cancelled = threading.Event()
            robot.set_target.side_effect = lambda **kwargs: cancelled.set()
            process.terminate.side_effect = None  # Simulate a player that ignores terminate.
            process.wait.side_effect = [subprocess.TimeoutExpired('fake paplay', 2), -9]
            with self.assertRaises(subprocess.TimeoutExpired):
                play(samples, 24000, robot, cancelled.is_set, 'game', motion)
            process.kill.assert_called_once()
            robot.goto_target.assert_called_once()
            self.assertTrue(process.stderr.closed)

    def test_failed_kill_cannot_skip_robot_rest_or_leak_audio_stderr(self):
        with self.playback() as (samples, robot, motion, process, event, sleep):
            cancelled = threading.Event()
            robot.set_target.side_effect = lambda **kwargs: cancelled.set()
            process.terminate.side_effect = None
            process.wait.side_effect = subprocess.TimeoutExpired('fake paplay', 2)
            with self.assertRaises(subprocess.TimeoutExpired):
                play(samples, 24000, robot, cancelled.is_set, 'game', motion)
            process.kill.assert_called_once()
            robot.goto_target.assert_called_once()
            self.assertTrue(process.stderr.closed)


if __name__ == '__main__':
    unittest.main()
