# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Recover an interrupted USB startup without replaying established narration."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from speech.scripts import worker
from tests.test_speech_pause import Clock


SINK = 'alsa_output.usb-Demo_Speaker-00.analog-stereo'


def process(code, error=''):
    result = MagicMock(returncode=code, stderr=io.BytesIO(error.encode()))
    result.poll.return_value = code
    return result


class PlaybackRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.samples = np.zeros(2400, dtype=np.float32)
        self.events = self.enterContext(patch.object(worker, 'event'))
        self.fallback = self.enterContext(patch.object(worker, 'speaker_sink'))

    def play(self, cancelled=lambda: False, **kwargs):
        worker.play(self.samples, 24000, kwargs.pop('robot', None), cancelled,
                    'game', sink=SINK, gainenabled=False, **kwargs)

    def test_early_disconnect_retries_same_wav_and_sink_once(self):
        failed = process(1, 'Stream error: Entity killed')
        recovered = process(0)
        files = []
        def spawn(arguments, **kwargs):
            files.append((arguments, Path(arguments[-1]).read_bytes()))
            return (failed, recovered)[len(files) - 1]
        robot, motion = MagicMock(), MagicMock()
        with patch.object(worker.subprocess, 'Popen', side_effect=spawn) as launch, \
                patch.object(worker, 'wait_for_speaker', return_value=True) as reconnect, \
                patch.dict('sys.modules', {'reachy_mini.utils': SimpleNamespace(create_head_pose=lambda: 'rest')}):
            self.play(robot=robot, motion=motion)
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(files[0], files[1])  # Same PCM, message gap, filename and target.
        self.assertIn('--device=' + SINK, files[1][0])
        self.assertIn('--property=node.dont-fallback=true', files[1][0])
        self.assertIn('--property=node.dont-reconnect=true', files[1][0])
        reconnect.assert_called_once_with(SINK, unittest.mock.ANY)
        self.assertEqual(robot.goto_target.call_count, 2)
        self.assertEqual(motion.begin.call_count, 2)
        self.assertTrue(failed.stderr.closed)
        self.assertTrue(recovered.stderr.closed)
        self.assertFalse(Path(files[0][0][-1]).exists())
        self.fallback.assert_not_called()
        endings = [call.kwargs for call in self.events.call_args_list if call.args[0] == 'audio_end']
        self.assertEqual([event['exit_code'] for event in endings], [1, 0])
        self.assertEqual([event['attempt'] for event in endings], [1, 2])

    def test_a_second_failure_does_not_retry_indefinitely(self):
        attempts = [process(1, 'Stream error: Entity killed') for _ in range(2)]
        with patch.object(worker.subprocess, 'Popen', side_effect=attempts) as launch, \
                patch.object(worker, 'wait_for_speaker', return_value=True) as reconnect:
            with self.assertRaises(worker.PlaybackError):
                self.play()
        self.assertEqual(launch.call_count, 2)
        reconnect.assert_called_once()
        self.assertTrue(all(attempt.stderr.closed for attempt in attempts))

    def test_later_interruption_does_not_repeat_already_spoken_text(self):
        failed = process(1, 'Stream error: Entity killed')
        with patch.object(worker.subprocess, 'Popen', return_value=failed) as launch, \
                patch.object(worker.time, 'monotonic', side_effect=[0, 2, 2]), \
                patch.object(worker, 'wait_for_speaker') as reconnect:
            with self.assertRaises(worker.PlaybackError):
                self.play()
        launch.assert_called_once()
        reconnect.assert_not_called()

    def test_permanent_error_is_not_retried(self):
        with patch.object(worker.subprocess, 'Popen', return_value=process(1, 'Invalid sample specification')) as launch, \
                patch.object(worker, 'wait_for_speaker') as reconnect:
            with self.assertRaises(worker.PlaybackError):
                self.play()
        launch.assert_called_once()
        reconnect.assert_not_called()

    def test_missing_original_speaker_does_not_start_a_second_stream(self):
        with patch.object(worker.subprocess, 'Popen', return_value=process(1, 'Stream error: Entity killed')) as launch, \
                patch.object(worker, 'wait_for_speaker', return_value=False):
            with self.assertRaises(worker.PlaybackError):
                self.play()
        launch.assert_called_once()
        self.fallback.assert_not_called()

    def test_reset_during_recovery_discards_old_audio(self):
        reset = False
        def recovering(*args):
            nonlocal reset
            reset = True
            return False
        with patch.object(worker.subprocess, 'Popen', return_value=process(1, 'Stream error: Entity killed')) as launch, \
                patch.object(worker, 'wait_for_speaker', side_effect=recovering):
            self.play(cancelled=lambda: reset)
        launch.assert_called_once()


class SpeakerReconnectTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.enterContext(patch.object(worker.time, 'monotonic', self.clock))
        self.enterContext(patch.object(worker.time, 'sleep', self.clock.sleep))

    def test_only_exact_sink_can_resume_after_reconnect(self):
        inventories = [json.dumps([{'name': 'another-speaker'}]), json.dumps([{'name': SINK}])]
        with patch.object(worker.subprocess, 'check_output', side_effect=inventories) as inventory:
            self.assertTrue(worker.wait_for_speaker(SINK, lambda: False))
        self.assertEqual(inventory.call_count, 2)
        self.assertGreaterEqual(self.clock.now, 100.5)
        self.assertLess(self.clock.now, 103)

    def test_missing_sink_stops_waiting_after_three_seconds(self):
        with patch.object(worker.subprocess, 'check_output', return_value='[{"name":"another-speaker"}]'):
            self.assertFalse(worker.wait_for_speaker(SINK, lambda: False))
        self.assertGreaterEqual(self.clock.now, 103)
        self.assertLess(self.clock.now, 103.1)

    def test_reset_interrupts_the_reconnect_wait(self):
        with patch.object(worker.subprocess, 'check_output') as inventory:
            self.assertFalse(worker.wait_for_speaker(SINK, lambda: self.clock.now >= 100.1))
        self.assertLess(self.clock.now, 100.16)
        inventory.assert_not_called()

    def test_reset_during_inventory_prevents_retry_even_when_sink_returns(self):
        reset = False
        def inventory(*args, **kwargs):
            nonlocal reset
            reset = True
            return json.dumps([{'name': SINK}])
        with patch.object(worker.subprocess, 'check_output', side_effect=inventory):
            self.assertFalse(worker.wait_for_speaker(SINK, lambda: reset))

    def test_inventory_error_then_reconnect_is_recoverable(self):
        with patch.object(worker.subprocess, 'check_output', side_effect=[
                OSError('Audio server reconnecting'), 'not JSON', json.dumps([{'name': SINK}])]):
            self.assertTrue(worker.wait_for_speaker(SINK, lambda: False))


if __name__ == '__main__':
    unittest.main()
