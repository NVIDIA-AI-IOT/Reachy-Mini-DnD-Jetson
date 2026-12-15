# SPDX-FileCopyrightText: Copyright (c) 2023-2025 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""One host-side writer combines live gaze with the existing recorded gestures.

Adapted from NVIDIA-AI-IOT/reachy-mini-jetson-assistant, app/movement_manager.py
at 2483880695d5c05f336a6126590a757082b1ef9a (Apache-2.0). The playback facade
accepts SpeakingMotion's samples; it does not choose or generate new gestures.
No SDK client, camera, or media stream is created here. The caller owns robot.
"""
from __future__ import annotations

import math
from numbers import Real
import threading
import time

import numpy as np

from speech.motion import REST_ANTENNAS


TICK_HZ = 50
FACE_STALE_SECONDS = .75
GESTURE_STALE_SECONDS = .25
GESTURE_LEAVE_SECONDS = .65
YAW_LIMIT_DEGREES = 20.0
PITCH_LIMIT_DEGREES = 12.0
FINAL_ROTATION_DEGREES = 35.0
FINAL_TRANSLATION_METERS = .025
ANTENNA_LIMIT_RADIANS = 1.5
# Camera error drives a bounded target; the shared sender still limits each
# composed pose. Faster tracking does not increase head-gesture amplitudes.
TRACKING_DEAD_ZONE = .08
FACE_ERROR_GAIN_DEGREES_PER_SECOND = 54.0
TRACKING_TARGET_RATE_DEGREES_PER_SECOND = 36.0
GAZE_RATE_DEGREES_PER_SECOND = 45.0
GAZE_SMOOTHING_SECONDS = .055
FINAL_ROTATION_RATE_DEGREES_PER_SECOND = 60.0
ANTENNA_RATE_RADIANS_PER_SECOND = 4.0
# SpeakingMotion samples use .8 of each official recording's antenna travel.
# Restore that full travel, independently of how far the head is looking aside.
ANTENNA_EXPRESSION_GAIN = 1.25


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError(label + ' must be a finite number')
    return float(value)


def _angle(rotation):
    return math.acos(float(np.clip((np.trace(rotation) - 1) / 2, -1, 1)))


def _pose(value):
    try:
        result = np.asarray(value, dtype=float)
    except (TypeError, ValueError):
        raise ValueError('Head pose must be a finite rigid 4 by 4 transform') from None
    if (result.shape != (4, 4) or not np.isfinite(result).all()
            or not np.allclose(result[3], [0, 0, 0, 1], atol=1e-6)
            or not np.allclose(result[:3, :3].T @ result[:3, :3], np.eye(3), atol=2e-3)
            or not math.isclose(float(np.linalg.det(result[:3, :3])), 1, abs_tol=2e-3)):
        raise ValueError('Head pose must be a finite rigid 4 by 4 transform')
    return result.copy()


def _antennas(value):
    try:
        result = np.asarray(value, dtype=float)
    except (TypeError, ValueError):
        raise ValueError('Antennas must contain two finite angles') from None
    if result.shape != (2,) or not np.isfinite(result).all():
        raise ValueError('Antennas must contain two finite angles')
    return np.clip(result, -ANTENNA_LIMIT_RADIANS, ANTENNA_LIMIT_RADIANS)


class TrackingMotionController:
    """Thread-safe targets; only the 50 Hz loop sends commands to the robot.

    Feed monotonic capture timestamps, not arrival times, to reject stale or
    repeated video frames. Positive image x looks right (negative robot yaw);
    positive image y looks down (positive pitch). No body commands are sent.
    """

    def __init__(self, robot, event=None, *, clock=time.monotonic):
        from reachy_mini.utils import create_head_pose
        from reachy_mini.utils.interpolation import compose_world_offset, linear_pose_interpolation
        self._robot, self._event, self._clock = robot, event, clock
        self._create_pose = create_head_pose
        self._compose = compose_world_offset
        self._interpolate = linear_pose_interpolation
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._returned = threading.Event()
        self._returned.set()
        self._thread = None
        self._closed = False
        self._neutral = np.eye(4)
        self._rest = np.asarray(REST_ANTENNAS)
        self._target = np.zeros(2)  # yaw, pitch, in degrees
        self._gaze = np.zeros(2)
        self._face_time = None
        self._face_active = False
        self._gesture_head = self._neutral.copy()
        self._gesture_antennas = self._rest.copy()
        self._gesture_time = None
        self._fade_started = None
        self._fade_duration = GESTURE_LEAVE_SECONDS
        self._return_generation = 0
        self._head = self._neutral.copy()
        self._antennas = self._rest.copy()
        self._last_tick = None
        self._writes = 0
        self._last_error = None
        self._last_error_time = -math.inf

    def start(self):
        with self._lock:
            self._open()
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, name='reachy-motion', daemon=True)
            self._thread.start()

    def close(self):
        """Stop and join the writer before the caller rests/closes its robot."""
        with self._lock:
            self._closed = True
            self._stop.set()
            self._returned.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
            if thread.is_alive():
                raise RuntimeError('Reachy motion writer has not stopped')

    def _open(self):
        if self._closed:
            raise RuntimeError('Reachy motion controller is closed')

    def _fresh_time(self, observed_at):
        now = self._clock()
        observed = now if observed_at is None else _number(observed_at, 'Capture time')
        if observed > now + .05:
            raise ValueError('Capture time must use the local monotonic clock')
        if (now - observed > FACE_STALE_SECONDS
                or self._face_time is not None and observed <= self._face_time):
            return None
        return observed

    def set_tracking_target(self, yaw_degrees, pitch_degrees, *, observed_at=None):
        target = np.array([_number(yaw_degrees, 'Yaw'), _number(pitch_degrees, 'Pitch')])
        with self._lock:
            self._open()
            observed = self._fresh_time(observed_at)
            if observed is None:
                return False
            self._target = np.clip(target, [-YAW_LIMIT_DEGREES, -PITCH_LIMIT_DEGREES],
                                   [YAW_LIMIT_DEGREES, PITCH_LIMIT_DEGREES])
            self._face_time, self._face_active = observed, True
        return True

    def set_face_error(self, x, y, *, observed_at=None):
        error = np.clip([_number(x, 'Face x'), _number(y, 'Face y')], -1, 1)
        with self._lock:
            self._open()
            observed = self._fresh_time(observed_at)
            if observed is None:
                return False
            # A pause must not accumulate a large catch-up turn on the next frame.
            dt = .1 if self._face_time is None else min(.25, observed - self._face_time)
            delta = error * [-FACE_ERROR_GAIN_DEGREES_PER_SECOND, FACE_ERROR_GAIN_DEGREES_PER_SECOND] * dt
            step_limit = TRACKING_TARGET_RATE_DEGREES_PER_SECOND * dt
            delta = np.clip(delta, -step_limit, step_limit)
            centered = np.abs(error) <= TRACKING_DEAD_ZONE
            target = np.where(centered, self._gaze, self._target + delta)
            self._target = np.clip(target, [-YAW_LIMIT_DEGREES, -PITCH_LIMIT_DEGREES],
                                   [YAW_LIMIT_DEGREES, PITCH_LIMIT_DEGREES])
            self._face_time, self._face_active = observed, True
        return True

    def face_lost(self):
        """Hold current gaze, rather than scanning or following an old frame."""
        with self._lock:
            if not self._closed:
                self._face_active = False
                self._target = self._gaze.copy()

    def set_target(self, head=None, antennas=None, body_yaw=None):
        """Playback facade: publish a recording offset, never write a motor."""
        if body_yaw is not None:
            raise ValueError('Background tracking does not command body yaw')
        if head is None and antennas is None:
            raise ValueError('Supply a head pose or antennas')
        pose = None if head is None else _pose(head)
        angles = None if antennas is None else _antennas(antennas)
        with self._lock:
            self._open()
            if pose is not None:
                self._gesture_head = self._limit_pose(pose)
            if angles is not None:
                self._gesture_antennas = angles
            self._gesture_time = self._clock()
            self._fade_started = None
            self._return_generation += 1
            self._returned.clear()

    def goto_target(self, head=None, antennas=None, duration=.5, body_yaw=None):
        """Playback cleanup clears its gesture; it preserves the live gaze.

        Only a neutral return is accepted. The existing worker connects/rests
        the raw robot before wrapping it, and closes this writer before its
        final raw-robot neutral return.
        """
        duration = _number(duration, 'Return duration')
        if not 0 < duration <= 5:
            raise ValueError('Return duration must be between zero and five seconds')
        if (body_yaw is not None or head is not None and not np.allclose(_pose(head), self._neutral)
                or antennas is not None and not np.allclose(_antennas(antennas), self._rest)):
            raise ValueError('Playback may only return the gesture to neutral')
        with self._lock:
            self._open()
            now = self._clock()
            pose, angles, _ = self._gesture(now)
            self._gesture_head, self._gesture_antennas = pose, angles
            self._begin_return(now, duration)
        if not self._returned.wait(duration + .5):
            raise RuntimeError('Reachy gesture return did not finish')

    def snapshot(self):
        with self._lock:
            age = None if self._face_time is None else max(0, self._clock() - self._face_time)
            return {
                'running': self._thread is not None and self._thread.is_alive(),
                'closed': self._closed,
                'writes': self._writes,
                'tracking_age_seconds': None if age is None else round(age, 3),
                'tracking_active': self._face_active and age is not None and age <= FACE_STALE_SECONDS,
                'target_yaw_degrees': round(float(self._target[0]), 3),
                'target_pitch_degrees': round(float(self._target[1]), 3),
                'gesture_active': self._gesture_time is not None or self._fade_started is not None,
                'last_error': self._last_error,
            }

    def _begin_return(self, now, duration):
        self._gesture_time = None
        self._fade_started, self._fade_duration = now, duration
        self._return_generation += 1
        self._returned.clear()

    def _gesture(self, now):
        if self._gesture_time is not None:
            if now - self._gesture_time <= GESTURE_STALE_SECONDS:
                return self._gesture_head.copy(), self._gesture_antennas.copy(), True
            self._begin_return(now, GESTURE_LEAVE_SECONDS)
        if self._fade_started is None:
            return self._neutral.copy(), self._rest.copy(), False
        progress = min(1, max(0, (now - self._fade_started) / self._fade_duration))
        alpha = progress ** 3 * (10 - 15 * progress + 6 * progress ** 2)
        pose = self._interpolate(self._gesture_head, self._neutral, alpha)
        angles = self._gesture_antennas + alpha * (self._rest - self._gesture_antennas)
        if progress >= 1:
            self._fade_started = None
            self._gesture_head, self._gesture_antennas = self._neutral.copy(), self._rest.copy()
        return pose, angles, progress < 1

    def _limit_pose(self, pose):
        angle = _angle(pose[:3, :3])
        limit = math.radians(FINAL_ROTATION_DEGREES)
        if angle > limit:
            pose = self._interpolate(self._neutral, pose, limit / angle)
        else:
            pose = pose.copy()
        pose[:3, 3] = np.clip(pose[:3, 3], -FINAL_TRANSLATION_METERS, FINAL_TRANSLATION_METERS)
        return pose

    def _run(self):
        while not self._stop.is_set():
            started = self._clock()
            self._tick(started)
            self._stop.wait(max(0, 1 / TICK_HZ - (self._clock() - started)))

    def _tick(self, now=None):
        now = self._clock() if now is None else now
        with self._lock:
            if self._closed:
                return
            dt = 1 / TICK_HZ if self._last_tick is None else min(.05, max(0, now - self._last_tick))
            self._last_tick = now
            if self._face_time is None or now - self._face_time > FACE_STALE_SECONDS:
                self._face_active = False
                self._target = self._gaze.copy()
            if self._face_active:
                change = (self._target - self._gaze) * (1 - math.exp(-dt / GAZE_SMOOTHING_SECONDS))
                step_limit = GAZE_RATE_DEGREES_PER_SECOND * dt
                self._gaze += np.clip(change, -step_limit, step_limit)
            gesture_head, gesture_antennas, active = self._gesture(now)
            load = max(abs(self._gaze[0]) / YAW_LIMIT_DEGREES,
                       abs(self._gaze[1]) / PITCH_LIMIT_DEGREES)
            scale = max(.55, 1 - .45 * min(1, load))
            expressive = self._interpolate(self._neutral, gesture_head, scale)
            gaze = self._create_pose(yaw=float(self._gaze[0]), pitch=float(self._gaze[1]), degrees=True)
            target = self._limit_pose(self._compose(expressive, gaze))
            angle = _angle(target[:3, :3] @ self._head[:3, :3].T)
            distance = float(np.linalg.norm(target[:3, 3] - self._head[:3, 3]))
            alpha = min(1, math.radians(FINAL_ROTATION_RATE_DEGREES_PER_SECOND) * dt / max(angle, 1e-9),
                        .05 * dt / max(distance, 1e-9))
            head = self._interpolate(self._head, target, alpha)
            antennas = self._rest + ANTENNA_EXPRESSION_GAIN * (gesture_antennas - self._rest)
            antennas = np.clip(antennas, -ANTENNA_LIMIT_RADIANS, ANTENNA_LIMIT_RADIANS)
            antenna_step = ANTENNA_RATE_RADIANS_PER_SECOND * dt
            antennas = self._antennas + np.clip(antennas - self._antennas, -antenna_step, antenna_step)
            # Suppress unchanged poses once settled; tracking has no idle motor chatter.
            changed = (self._writes == 0 or self._last_error is not None
                       or not np.allclose(head, self._head, atol=1e-5)
                       or not np.allclose(antennas, self._antennas, atol=1e-5))
            self._head, self._antennas = head, antennas
            returned, return_generation = not active, self._return_generation
        if not changed:
            if returned:
                self._finish_return(return_generation)
            return
        try:
            self._robot.set_target(head=head, antennas=antennas)
            with self._lock:
                self._writes += 1
                self._last_error = None
        except Exception as exc:
            with self._lock:
                self._last_error = str(exc)
                report = now - self._last_error_time >= 2
                if report:
                    self._last_error_time = now
            if report and self._event is not None:
                try:
                    self._event('tracking_motion_error', error=str(exc))
                except Exception:
                    pass
        finally:
            if returned:
                self._finish_return(return_generation)

    def _finish_return(self, generation):
        with self._lock:
            if generation == self._return_generation:
                self._returned.set()
