# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Speech timing tests without loading Kokoro or touching robot hardware."""
import unittest

from speech.scripts.worker import TurnPause


class Clock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class SpeechPauseTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.pause = TurnPause(clock=self.clock, sleep=self.clock.sleep)

    def test_first_reply_has_no_delay(self):
        self.assertTrue(self.pause.wait(1, lambda: False))
        self.assertEqual(self.clock.sleeps, [])

    def test_next_reply_waits_one_second(self):
        self.pause.finished(1)
        self.assertTrue(self.pause.wait(1, lambda: False))
        self.assertAlmostEqual(self.clock.now, 101.0)
        self.assertLessEqual(max(self.clock.sleeps), .05)

    def test_synthesis_time_counts_toward_pause(self):
        self.pause.finished(1)
        self.clock.now += .25
        self.assertTrue(self.pause.wait(1, lambda: False))
        self.assertAlmostEqual(sum(self.clock.sleeps), .75)
        self.assertAlmostEqual(self.clock.now, 101.0)

    def test_no_added_delay_after_slow_synthesis_or_player_thinking(self):
        self.pause.finished(1)
        self.clock.now += 3
        self.assertTrue(self.pause.wait(1, lambda: False))
        self.assertEqual(self.clock.sleeps, [])

    def test_new_adventure_does_not_inherit_old_pause(self):
        self.pause.finished(1)
        self.assertTrue(self.pause.wait(2, lambda: False))
        self.assertEqual(self.clock.sleeps, [])

    def test_cancelled_reply_never_plays_even_without_a_pause(self):
        self.assertFalse(self.pause.wait(1, lambda: True))
        self.pause.finished(1)
        self.assertFalse(self.pause.wait(1, lambda: True))
        self.assertFalse(self.pause.wait(2, lambda: True))
        self.assertEqual(self.clock.sleeps, [])

    def test_reset_or_shutdown_interrupts_pause_promptly(self):
        self.pause.finished(1)
        cancelled_at = self.clock.now + .02
        self.assertFalse(self.pause.wait(1, lambda: self.clock.now >= cancelled_at))
        self.assertLessEqual(self.clock.now - cancelled_at, .05)
        self.assertEqual(len(self.clock.sleeps), 1)

    def test_each_completed_reply_starts_a_fresh_pause(self):
        self.pause.finished(1)
        self.clock.now += 10
        self.pause.finished(1)
        self.assertTrue(self.pause.wait(1, lambda: False))
        self.assertAlmostEqual(self.clock.now, 111.0)


if __name__ == '__main__':
    unittest.main()
