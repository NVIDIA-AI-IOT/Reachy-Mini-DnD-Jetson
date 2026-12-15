# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise live gaze/official-gesture composition with an inert robot and SDK math."""
import math
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from speech.motion import REST_ANTENNAS
from speech.tracking_motion import (FACE_STALE_SECONDS, FINAL_ROTATION_DEGREES,
                                    FINAL_TRANSLATION_METERS, GESTURE_LEAVE_SECONDS,
                                    GESTURE_STALE_SECONDS, TrackingMotionController)


def pose(yaw=0, pitch=0, roll=0, degrees=True):
    yaw, pitch, roll = np.radians([yaw, pitch, roll]) if degrees else (yaw, pitch, roll)
    cy, sy, cp, sp, cr, sr = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch), math.cos(roll), math.sin(roll)
    result = np.eye(4)
    result[:3, :3] = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]]) @ np.array(
        [[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]]) @ np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]])
    return result


def interpolate(start, end, fraction):
    # SDK stand-in for its documented shortest-path rotation interpolation;
    # no robot package or SciPy dependency in the minimal test environment.
    result = start + fraction * (end - start)
    relative = start[:3, :3].T @ end[:3, :3]
    angle = math.acos(float(np.clip((np.trace(relative) - 1) / 2, -1, 1)))
    if angle < 1e-8:
        result[:3, :3] = end[:3, :3]
    else:
        x, y, z = np.array([relative[2, 1] - relative[1, 2], relative[0, 2] - relative[2, 0],
                            relative[1, 0] - relative[0, 1]]) / (2 * math.sin(angle))
        cross = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
        increment = np.eye(3) + math.sin(angle * fraction) * cross + (1 - math.cos(angle * fraction)) * (cross @ cross)
        result[:3, :3] = start[:3, :3] @ increment
    return result


def compose(recording, gaze):
    result = recording.copy()
    result[:3, :3] = gaze[:3, :3] @ recording[:3, :3]
    result[:3, 3] = gaze[:3, 3] + recording[:3, 3]
    return result


def yaw(head):
    return math.degrees(math.atan2(head[1, 0], head[0, 0]))


def rotation_angle(head):
    return math.degrees(math.acos(float(np.clip((np.trace(head[:3, :3]) - 1) / 2, -1, 1))))


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Robot:
    def __init__(self):
        self.writes = []
        self.fail_next = False

    def set_target(self, **target):
        if self.fail_next:
            self.fail_next = False
            raise OSError('temporarily disconnected')
        self.writes.append((threading.get_ident(), {key: value.copy() for key, value in target.items()}))


class TrackingMotionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict('sys.modules', {
            'reachy_mini.utils': SimpleNamespace(create_head_pose=pose),
            'reachy_mini.utils.interpolation': SimpleNamespace(
                linear_pose_interpolation=interpolate, compose_world_offset=compose),
        }))
        self.clock, self.robot = Clock(), Robot()
        self.events = []
        self.motion = TrackingMotionController(self.robot, lambda *args, **kw: self.events.append((args, kw)),
                                               clock=self.clock)
        self.addCleanup(self.motion.close)

    def tick(self, count=1, *, tracking=None, gesture=None):
        for _ in range(count):
            self.clock.now += .02
            if tracking is not None:
                self.motion.set_tracking_target(*tracking, observed_at=self.clock())
            if gesture is not None:
                self.motion.set_target(head=gesture, antennas=np.array(REST_ANTENNAS) + [.3, -.4])
            self.motion._tick()

    def last(self):
        return self.robot.writes[-1][1]

    def test_live_gaze_and_recording_both_reach_one_composed_command(self):
        gesture = pose(roll=8)
        gesture[0, 3] = .005
        self.motion.set_tracking_target(10, 0)
        self.motion.set_target(head=gesture, antennas=REST_ANTENNAS)
        self.assertEqual(self.robot.writes, [])  # Producers never write motors.
        self.tick(60, tracking=(10, 0), gesture=gesture)
        command = self.last()
        self.assertAlmostEqual(yaw(command['head']), 10, delta=.05)
        self.assertGreater(abs(command['head'][2, 1]), .10)  # Recorded roll remains.
        self.assertGreater(command['head'][0, 3], .003)
        self.assertGreater(command['antennas'][0] - REST_ANTENNAS[0], .2)
        self.tick(90, tracking=(-10, 0), gesture=gesture)
        self.assertAlmostEqual(yaw(self.last()['head']), -10, delta=.05)
        self.assertGreater(abs(self.last()['head'][2, 1]), .10)
        self.assertTrue(all(set(command) == {'head', 'antennas'} for _, command in self.robot.writes))

    def test_playback_return_clears_gesture_without_clearing_gaze(self):
        self.tick(60, tracking=(8, 0), gesture=pose(roll=10))
        errors = []
        def finish():
            try:
                self.motion.goto_target(head=pose(), antennas=REST_ANTENNAS, duration=.4)
            except Exception as exc:
                errors.append(exc)
        returning = threading.Thread(target=finish)
        returning.start()
        deadline = time.monotonic() + .3
        while self.motion._fade_started is None and time.monotonic() < deadline:
            time.sleep(.001)
        self.assertIsNotNone(self.motion._fade_started)
        self.tick(35, tracking=(8, 0))
        returning.join(.2)
        self.assertFalse(returning.is_alive())
        self.assertEqual(errors, [])
        np.testing.assert_allclose(self.last()['antennas'], REST_ANTENNAS, atol=1e-5)
        self.assertAlmostEqual(yaw(self.last()['head']), 8, delta=.05)
        self.assertLess(abs(self.last()['head'][2, 1]), .001)
        self.assertFalse(self.motion.snapshot()['gesture_active'])

    def test_stalled_playback_fades_instead_of_holding_a_gesture_forever(self):
        self.tick(12, gesture=pose(roll=10))
        before = self.last()['antennas'].copy()
        self.clock.now += GESTURE_STALE_SECONDS + .01
        self.motion._tick()
        np.testing.assert_allclose(self.last()['antennas'], before)
        self.tick(math.ceil(GESTURE_LEAVE_SECONDS / .02) + 5)
        np.testing.assert_allclose(self.last()['antennas'], REST_ANTENNAS, atol=1e-5)
        self.assertLess(rotation_angle(self.last()['head']), .01)
        self.assertFalse(self.motion.snapshot()['gesture_active'])

    def test_stale_duplicate_or_lost_faces_do_not_keep_turning(self):
        self.motion.set_tracking_target(20, 0)
        self.tick(10)
        current = yaw(self.last()['head'])
        stamp = self.clock()
        self.assertTrue(self.motion.set_face_error(1, 0, observed_at=stamp))
        self.assertFalse(self.motion.set_face_error(1, 0, observed_at=stamp))
        self.clock.now += FACE_STALE_SECONDS + .01
        self.motion._tick()
        self.assertAlmostEqual(yaw(self.last()['head']), current, places=4)
        self.assertFalse(self.motion.set_face_error(-1, 0, observed_at=stamp))
        self.assertFalse(self.motion.snapshot()['tracking_active'])
        self.assertTrue(self.motion.set_face_error(-1, 0, observed_at=self.clock()))
        self.motion.face_lost()
        self.tick(10)
        self.assertAlmostEqual(yaw(self.last()['head']), current, places=4)
        self.tick(10, gesture=pose(roll=5))
        self.assertGreater(abs(self.last()['head'][2, 1]), .02)  # Lost face does not kill speech motion.

    def test_face_errors_have_known_signs_dead_zone_and_bounded_targets(self):
        self.motion.set_face_error(1, 1)
        state = self.motion.snapshot()
        self.assertLess(state['target_yaw_degrees'], 0)
        self.assertGreater(state['target_pitch_degrees'], 0)
        self.tick(20)
        self.motion.set_face_error(.01, -.01)
        target = self.motion.snapshot()
        self.tick(10)
        self.assertAlmostEqual(yaw(self.last()['head']), target['target_yaw_degrees'], delta=.01)
        self.clock.now += .2
        self.motion.set_tracking_target(-100, 100)
        self.assertEqual(self.motion.snapshot()['target_yaw_degrees'], -20)
        self.assertEqual(self.motion.snapshot()['target_pitch_degrees'], 12)

    def test_gaze_reaches_ninety_percent_of_an_eighteen_degree_step_in_half_a_second(self):
        reached = None
        for sample in range(50):
            self.tick(tracking=(18, 0))
            if reached is None and yaw(self.last()['head']) >= 16.2:
                reached = (sample + 1) * .02
        self.assertIsNotNone(reached)
        self.assertLessEqual(reached, .5)
        self.assertLessEqual(yaw(self.last()['head']), 18.001)

    def test_camera_feedback_follows_a_person_without_waiting_for_large_offsets(self):
        halfway = None
        # Person is 20 degrees to the right; 80-degree horizontal camera FOV.
        # Five fresh frames/second models the old capture rate independently
        # of this controller change and includes camera-in-the-loop feedback.
        for sample in range(100):
            self.clock.now += .02
            current = yaw(self.last()['head']) if self.robot.writes else 0
            if sample % 10 == 0:
                self.motion.set_face_error((20 + current) / 40, 0, observed_at=self.clock())
            self.motion._tick()
            if halfway is None and yaw(self.last()['head']) <= -10:
                halfway = (sample + 1) * .02
        self.assertIsNotNone(halfway)
        self.assertLessEqual(halfway, .65)
        self.assertLess(yaw(self.last()['head']), -15)
        self.assertGreaterEqual(yaw(self.last()['head']), -20)

    def test_small_face_offset_is_followed_but_centered_jitter_is_held(self):
        self.clock.now += .1
        self.motion.set_face_error(.12, 0)
        self.tick(5)
        self.assertLess(yaw(self.last()['head']), -.3)
        self.motion.set_face_error(.04, -.03)
        held = yaw(self.last()['head'])
        self.tick(10)
        self.assertAlmostEqual(yaw(self.last()['head']), held, places=4)

    def test_recorded_antenna_expression_keeps_its_full_range_at_gaze_limits(self):
        offset = np.array([.4, -.5])
        observed = []
        for gaze in ((0, 0), (20, 12), (-20, -12)):
            for _ in range(80):
                self.clock.now += .02
                self.motion.set_tracking_target(*gaze, observed_at=self.clock())
                self.motion.set_target(head=pose(), antennas=np.asarray(REST_ANTENNAS) + offset)
                self.motion._tick()
            observed.append(self.last()['antennas'].copy())
        for angles in observed:
            # Input is already reduced to 80% by SpeakingMotion. This restores
            # the official recorded antenna travel even while looking aside.
            np.testing.assert_allclose(angles, np.asarray(REST_ANTENNAS) + offset * 1.25, atol=1e-5)
        np.testing.assert_allclose(observed[0], observed[1])
        np.testing.assert_allclose(observed[0], observed[2])

    def test_invalid_inputs_are_rejected_before_changing_targets(self):
        for invalid in (float('nan'), float('inf'), True, '1'):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.motion.set_face_error(invalid, 0)
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.motion.set_tracking_target(0, invalid)
        with self.assertRaises(ValueError):
            self.motion.set_tracking_target(0, 0, observed_at=self.clock() + 10)
        invalid_pose = pose()
        invalid_pose[0, 0] = 2
        for bad in (np.zeros((3, 3)), np.full((4, 4), np.nan), invalid_pose):
            with self.subTest(head=bad), self.assertRaises(ValueError):
                self.motion.set_target(head=bad)
        for bad in ([1], [0, float('nan')]):
            with self.subTest(antennas=bad), self.assertRaises(ValueError):
                self.motion.set_target(antennas=bad)
        with self.assertRaises(ValueError):
            self.motion.set_target(head=pose(), body_yaw=0)
        with self.assertRaises(ValueError):
            self.motion.goto_target(head=pose(yaw=10))
        self.assertEqual(self.robot.writes, [])
        self.assertEqual(self.motion.snapshot()['target_yaw_degrees'], 0)

    def test_composition_caps_pose_antenna_travel_and_per_tick_speed(self):
        extreme = pose(yaw=120)
        extreme[:3, 3] = [.3, -.3, .3]
        for _ in range(70):
            self.clock.now += .02
            self.motion.set_tracking_target(200, -100)
            self.motion.set_target(head=extreme, antennas=[100, -100])
            self.motion._tick()
        previous = np.eye(4)
        previous_antennas = np.asarray(REST_ANTENNAS)
        for _, command in self.robot.writes:
            head, antennas = command['head'], command['antennas']
            self.assertLessEqual(rotation_angle(head), FINAL_ROTATION_DEGREES + 1e-6)
            self.assertLessEqual(float(np.abs(head[:3, 3]).max()), FINAL_TRANSLATION_METERS + 1e-6)
            self.assertLessEqual(float(np.abs(antennas).max()), 1.5)
            difference = head.copy()
            difference[:3, :3] = head[:3, :3] @ previous[:3, :3].T
            self.assertLessEqual(rotation_angle(difference), 1.21)
            self.assertLessEqual(float(np.abs(antennas - previous_antennas).max()), .081)
            previous, previous_antennas = head, antennas

    def test_motor_failure_is_reported_and_retried_without_stopping_gestures(self):
        self.tick()
        self.robot.fail_next = True
        self.tick(1, gesture=pose(yaw=1))
        self.assertEqual(len(self.events), 1)
        self.assertIn('disconnected', self.motion.snapshot()['last_error'])
        previous = len(self.robot.writes)
        self.tick(1, gesture=pose(yaw=1))
        self.assertGreater(len(self.robot.writes), previous)
        self.assertIsNone(self.motion.snapshot()['last_error'])

    def test_concurrent_producers_never_write_motors_and_close_stops_writer(self):
        real = TrackingMotionController(self.robot)
        self.addCleanup(real.close)
        real.start()
        producer_ids = []
        def produce_faces():
            producer_ids.append(threading.get_ident())
            for _ in range(12):
                real.set_face_error(.8, .2)
                time.sleep(.003)
        def produce_gestures():
            producer_ids.append(threading.get_ident())
            for _ in range(12):
                real.set_target(head=pose(roll=8), antennas=REST_ANTENNAS)
                time.sleep(.003)
        producers = [threading.Thread(target=produce_faces), threading.Thread(target=produce_gestures)]
        for thread in producers:
            thread.start()
        for thread in producers:
            thread.join(1)
            self.assertFalse(thread.is_alive())
        time.sleep(.03)
        real.close()
        count = len(self.robot.writes)
        self.assertGreater(count, 1)
        writer_ids = {ident for ident, _ in self.robot.writes}
        self.assertEqual(len(writer_ids), 1)
        self.assertTrue(writer_ids.isdisjoint(producer_ids))
        self.assertNotIn(threading.get_ident(), writer_ids)
        time.sleep(.04)
        self.assertEqual(len(self.robot.writes), count)
        self.assertFalse(real.snapshot()['running'])
        with self.assertRaises(RuntimeError):
            real.set_target(head=pose())
        with self.assertRaises(RuntimeError):
            real.start()


if __name__ == '__main__':
    unittest.main()
