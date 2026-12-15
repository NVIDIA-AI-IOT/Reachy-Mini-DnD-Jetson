# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Host-only lifecycle for optional camera tracking and the shared motion writer.

No images, identities, or camera routes are exposed to the game or its UI.
The existing worker owns this runtime and the underlying robot connection.
"""
import json
import os
from pathlib import Path
import threading
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]


class TrackingShutdownError(RuntimeError):
    """The shared writer may still be alive; never resume direct motor writes."""


def _write_status(value):
    path = ROOT / 'runtime' / 'face-tracking.json'
    path.parent.mkdir(exist_ok=True)
    temporary = path.with_suffix('.pending')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(value, stream, allow_nan=False)
    os.replace(temporary, path)


class TrackingRuntime:
    def __init__(self, motion, camera, tracker, emit):
        self.motion, self.camera, self.tracker = motion, camera, tracker
        self.emit = emit
        self._stop = threading.Event()
        self._thread = None
        self._closed = False
        self._shutdown_error = None

    def start(self):
        self.motion.start()
        self.camera.start()
        self.tracker.start()
        self._thread = threading.Thread(target=self._monitor, name='tracking-status', daemon=True)
        self._thread.start()
        self.emit('tracking_started', backend='opencv_cpu', ui=False, microphone=False)

    def snapshot(self):
        return {
            'time': datetime.now(timezone.utc).isoformat(),
            'enabled': True,
            'running': not self._closed,
            'camera': self.camera.snapshot(),
            'tracker': self.tracker.snapshot(),
            'motion': self.motion.snapshot(),
        }

    def _report(self):
        try:
            _write_status(self.snapshot())
        except Exception as exc:
            self.emit('tracking_status_error', error=str(exc))

    def _monitor(self):
        while not self._stop.is_set():
            self._report()
            self._stop.wait(5)

    def close(self):
        if self._closed:
            if self._shutdown_error:
                raise self._shutdown_error
            return
        self._closed = True
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        # Remove producers first. Only after the shared writer stops may the
        # worker return the raw robot to rest and close its existing connection.
        for name, component in [('tracker', self.tracker), ('camera', self.camera),
                                ('motion', self.motion)]:
            try:
                component.close()
            except Exception as exc:
                self.emit('tracking_stop_error', component=name, error=str(exc))
                if name == 'motion':
                    self._shutdown_error = TrackingShutdownError('Shared motion writer did not stop; close the robot connection.')
        self._report()
        if self._shutdown_error:
            raise self._shutdown_error


def start_tracking(robot, connection, emit):
    """Return a running facade, or preserve speaking gestures if tracking fails."""
    runtime = None
    try:
        from speech.face_tracking import FaceTrackingConfig, FaceTracker
        config = FaceTrackingConfig.from_env()
        if not config.enabled:
            return None
        if connection.mode != 'wireless':
            raise ValueError('Background face tracking currently requires Reachy Mini Wireless.')
        from speech.tracking_camera import WirelessTrackingCamera
        from speech.tracking_motion import TrackingMotionController
        motion = TrackingMotionController(robot, event=emit)
        camera = WirelessTrackingCamera(connection, event=emit,
                                       width=config.max_width, fps=config.fps)
        tracker = FaceTracker(camera, motion, config, event=emit)
        runtime = TrackingRuntime(motion, camera, tracker, emit)
        runtime.start()
        return runtime
    except Exception as exc:
        if runtime is not None:
            runtime.close()
        error = str(exc)
        emit('tracking_error', error=error)
        try:
            _write_status({'time': datetime.now(timezone.utc).isoformat(),
                           'enabled': True, 'running': False, 'error': error})
        except OSError:
            pass
        return None
