# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixed official playlists without a robot, network, or recorded audio player."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from speech.motion import DATASET, GESTURES, PLAYLISTS, REST_ANTENNAS, SpeakingMotion


def neutral():
    return np.eye(4)


def interpolate(start, end, alpha):
    return start + alpha * (end - start)


class Recording:
    duration = 1.0

    def evaluate(self, t):
        if not 0 <= t < self.duration:
            raise ValueError('Recording evaluated outside its duration')
        head = neutral()
        head[0, 3] = .01 + .02 * t
        return head, np.asarray(REST_ANTENNAS) + [.2 + t, -.2 - t], 5.0


class Transition:
    def __init__(self, start_head, end_head, start_antennas, end_antennas,
                 start_yaw, end_yaw, duration, technique):
        self.start_head, self.end_head = start_head.copy(), end_head.copy()
        self.start_antennas, self.end_antennas = start_antennas.copy(), end_antennas.copy()
        self.duration = duration
        if technique != 'minimum_jerk' or start_yaw != 0 or end_yaw != 0:
            raise AssertionError('Recorded moves must use smooth SDK transitions without body yaw')

    def evaluate(self, t):
        alpha = t / self.duration
        return (interpolate(self.start_head, self.end_head, alpha),
                interpolate(self.start_antennas, self.end_antennas, alpha), 0)


class OfficialMotionTests(unittest.TestCase):
    def setUp(self):
        self.recordings = {name: Recording() for names in PLAYLISTS.values() for name in names}
        self.library = Mock()
        self.library.get.side_effect = lambda name: self.recordings[name]
        self.loader = Mock(return_value=self.library)
        self.enterContext(patch.dict('sys.modules', {
            'reachy_mini.motion.recorded_move': SimpleNamespace(RecordedMoves=self.loader),
            'reachy_mini.motion.goto': SimpleNamespace(GotoMove=Transition),
            'reachy_mini.utils': SimpleNamespace(create_head_pose=neutral),
            'reachy_mini.utils.interpolation': SimpleNamespace(
                linear_pose_interpolation=interpolate,
                InterpolationTechnique=SimpleNamespace(MIN_JERK='minimum_jerk')),
        }))

    def test_speaking_rotates_across_replies_instead_of_restarting_one_move(self):
        motion = SpeakingMotion()
        seen = []
        for _ in range(len(GESTURES) + 1):
            motion.set_cue('speaking')
            motion.begin()
            motion.evaluate(0)
            seen.append(motion.active_name)
        self.assertEqual(seen, list(GESTURES) + [GESTURES[0]])
        self.assertGreater(len(set(seen)), 4)
        self.loader.assert_called_once_with(DATASET)
        self.assertEqual(set(call.args[0] for call in self.library.get.call_args_list),
                         set(self.recordings))

    def test_victory_uses_official_celebrations_and_restarts_on_playback_retry(self):
        motion = SpeakingMotion()
        motion.set_cue('victory')
        motion.begin()
        seen = []
        for index in range(len(PLAYLISTS['victory'])):
            motion.evaluate(index * 1.45 + .01)
            seen.append(motion.active_name)
        self.assertEqual(tuple(seen), PLAYLISTS['victory'])
        motion.begin()  # USB recovery and Wireless playback use the same API.
        motion.evaluate(0)
        self.assertEqual(motion.active_name, 'success1')
        motion.set_cue('speaking')
        motion.begin()
        motion.evaluate(0)
        self.assertEqual(motion.active_name, GESTURES[0])

    def test_welcome_has_a_fixed_greeting_sequence(self):
        motion = SpeakingMotion()
        motion.begin('welcome')
        motion.evaluate(0)
        self.assertEqual(motion.active_name, 'welcoming1')
        motion.evaluate(1.46)
        self.assertEqual(motion.active_name, 'cheerful1')

    def test_missing_new_clips_preserve_existing_motion_for_every_cue(self):
        self.recordings = {name: Recording() for name in GESTURES[:4]}
        motion = SpeakingMotion()
        self.assertEqual(set(motion.unavailable), set(GESTURES[4:] + PLAYLISTS['victory']))
        loaded = self.library.get.call_count
        for cue in PLAYLISTS:
            motion.begin(cue)
            for elapsed in (0, .5, 4, 10):
                motion.evaluate(elapsed)
                self.assertIn(motion.active_name, self.recordings)
        # Playback never retries missing files or makes a library request.
        self.assertEqual(self.library.get.call_count, loaded)

    def test_unusable_clip_does_not_disable_the_remaining_recordings(self):
        self.recordings['success1'] = SimpleNamespace(duration=0)
        self.recordings['success2'] = SimpleNamespace(duration=float('nan'))
        motion = SpeakingMotion()
        motion.begin('victory')
        motion.evaluate(0)
        self.assertEqual(motion.active_name, 'enthusiastic1')
        self.assertEqual(motion.unavailable, ['success1', 'success2'])

    def test_empty_library_fails_explicitly_without_an_infinite_playback_loop(self):
        self.recordings = {}
        with self.assertRaisesRegex(ValueError, 'No supported official'):
            SpeakingMotion()

    def test_cues_cannot_select_arbitrary_recordings_or_motor_commands(self):
        motion = SpeakingMotion()
        for value in ('dance1', '../arbitrary', {'yaw': 90}, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                motion.set_cue(value)
        self.assertEqual(motion.cue, 'speaking')

    def test_sdk_transition_and_recorded_pose_keep_modest_travel(self):
        motion = SpeakingMotion()
        motion.begin()
        head, antennas = motion.evaluate(0)
        np.testing.assert_allclose(head, neutral())
        np.testing.assert_allclose(antennas, REST_ANTENNAS)
        head, antennas = motion.evaluate(.95)  # .45s transition, then .5s recording.
        self.assertAlmostEqual(head[0, 3], .75 * .02)
        np.testing.assert_allclose(antennas, np.asarray(REST_ANTENNAS) + .8 * np.array([.7, -.7]))
        before = motion.evaluate(1.4499)
        after = motion.evaluate(1.45)
        np.testing.assert_allclose(before[0], after[0])
        np.testing.assert_allclose(before[1], after[1])
        motion.begin()
        head, antennas = motion.evaluate(0)
        np.testing.assert_allclose(head, neutral())
        np.testing.assert_allclose(antennas, REST_ANTENNAS)


if __name__ == '__main__':
    unittest.main()
