# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Opt-in CPU face detection; no identity recognition, recordings, or downloads."""
from dataclasses import dataclass
import math
import os
from pathlib import Path
import threading
import time


@dataclass(frozen=True)
class FaceTrackingConfig:
    enabled: bool = False
    model_path: str = ''
    fps: float = 10.0
    max_width: int = 320
    confidence: float = .7
    max_frame_age: float = .75
    lost_hold: float = 1.0

    def __post_init__(self):
        for name, low, high in (('fps', 1, 10), ('confidence', .1, 1),
                                ('max_frame_age', .1, 2), ('lost_hold', 0, 5)):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f'Invalid face tracking {name}')
        if not isinstance(self.max_width, int) or not 160 <= self.max_width <= 640:
            raise ValueError('Face detection width must be between 160 and 640')
        if self.enabled and not self.model_path:
            raise ValueError('DND_FACE_MODEL_PATH must name a locally installed YuNet model')

    @classmethod
    def from_env(cls, environ=None):
        env = os.environ if environ is None else environ
        flag = env.get('DND_FACE_TRACKING', '0').strip().lower()
        if flag not in ('0', '1', 'false', 'true', 'no', 'yes', 'off', 'on'):
            raise ValueError('DND_FACE_TRACKING must be a boolean')
        if flag not in ('1', 'true', 'yes', 'on'):
            return cls()  # Disabled tracking does not validate unused model settings.
        return cls(enabled=True,
                   model_path=env.get('DND_FACE_MODEL_PATH', '').strip(),
                   fps=float(env.get('DND_FACE_FPS', '10')),
                   max_width=int(env.get('DND_FACE_WIDTH', '320')),
                   confidence=float(env.get('DND_FACE_CONFIDENCE', '.7')))


@dataclass(frozen=True)
class FaceBox:
    """Normalized box used only in memory; landmarks and identity are discarded."""
    x: float
    y: float
    width: float
    height: float
    confidence: float

    @property
    def center(self):
        return self.x + self.width / 2, self.y + self.height / 2

    def valid(self, threshold=.7):
        values = (self.x, self.y, self.width, self.height, self.confidence)
        return (all(isinstance(value, (int, float)) and math.isfinite(value) for value in values)
                and 0 <= self.x < 1 and 0 <= self.y < 1
                and self.width > 0 and self.height > 0
                and self.x + self.width <= 1.000001 and self.y + self.height <= 1.000001
                and threshold <= self.confidence <= 1)


def _iou(first, second):
    width = max(0, min(first.x + first.width, second.x + second.width) - max(first.x, second.x))
    height = max(0, min(first.y + first.height, second.y + second.height) - max(first.y, second.y))
    intersection = width * height
    return intersection / (first.width * first.height + second.width * second.height - intersection)


class FaceSelector:
    """Keep a geometrically nearby face instead of chasing confidence changes."""
    def __init__(self, confidence=.7, lost_hold=1.0):
        self.confidence = confidence
        self.lost_hold = lost_hold
        self.target = None
        self.last_seen = None

    def select(self, faces, observed_at):
        faces = [face for face in faces if isinstance(face, FaceBox) and face.valid(self.confidence)]
        if self.target is not None and self.last_seen is not None and observed_at - self.last_seen <= self.lost_hold:
            candidates = []
            for face in faces:
                overlap = _iou(self.target, face)
                distance = math.dist(self.target.center, face.center)
                ratio = (face.width * face.height) / (self.target.width * self.target.height)
                # Overlap handles ordinary motion; proximity handles a small
                # missed interval without immediately jumping across the table.
                proximity = min(.18, max(.06, .6 * max(self.target.width, self.target.height)))
                if overlap >= .15 or (distance <= proximity and .4 <= ratio <= 2.5):
                    candidates.append((overlap * 2 - distance, face.confidence, face))
            if not candidates:
                return None
            chosen = max(candidates, key=lambda item: item[:2])[2]
        elif faces:
            chosen = max(faces, key=lambda face: (face.confidence, face.width * face.height))
        else:
            self.target = None
            return None
        self.target = chosen
        self.last_seen = observed_at
        return chosen


class YuNetDetector:
    """Small local YuNet model, explicitly OpenCV CPU, with bounded image size."""
    def __init__(self, config):
        path = Path(config.model_path).expanduser()
        if not path.is_file():
            raise ValueError('Configured YuNet model is not installed locally')
        import cv2
        self.cv2 = cv2
        self.config = config
        # OpenCV thread count is process-wide; one thread bounds this lightweight
        # detector and avoids competing with local TTS and model serving.
        cv2.setNumThreads(1)
        self.detector = cv2.FaceDetectorYN.create(
            str(path), '', (config.max_width, config.max_width * 3 // 4),
            config.confidence, .3, 100,
            cv2.dnn.DNN_BACKEND_OPENCV, cv2.dnn.DNN_TARGET_CPU)

    def detect(self, frame):
        shape = getattr(frame, 'shape', ())
        if len(shape) != 3 or shape[2] != 3 or min(shape[:2]) <= 0:
            raise ValueError('Camera must provide a BGR image')
        height, width = shape[:2]
        scale = min(1, self.config.max_width / width, (self.config.max_width * 3 / 4) / height)
        size = max(1, round(width * scale)), max(1, round(height * scale))
        if size != (width, height):
            frame = self.cv2.resize(frame, size, interpolation=self.cv2.INTER_AREA)
        self.detector.setInputSize(size)
        _, rows = self.detector.detect(frame)
        if rows is None:
            return []
        width, height = size
        faces = []
        for row in rows:
            if len(row) < 15:
                continue
            x, y, box_width, box_height, score = (float(row[index]) for index in (0, 1, 2, 3, 14))
            if not all(math.isfinite(value) for value in (x, y, box_width, box_height, score)):
                continue
            left, top = max(0, x), max(0, y)
            right, bottom = min(width, x + box_width), min(height, y + box_height)
            if right - left < 4 or bottom - top < 4:
                continue
            face = FaceBox(left / width, top / height, (right - left) / width,
                           (bottom - top) / height, score)
            if face.valid(self.config.confidence):
                faces.append(face)
        return faces


class FaceTracker:
    """Poll only the camera's latest frame; never enqueue frames or robot moves.

    camera.latest_frame() returns (BGR image, local monotonic capture timestamp)
    or None, immediately. The owner starts/closes the camera and motion sender.
    """
    def __init__(self, camera, motion, config, *, detector=None, event=None, clock=time.monotonic):
        self.camera, self.motion, self.config = camera, motion, config
        self.detector = detector
        self.event = event
        self.clock = clock
        self.selector = FaceSelector(config.confidence, config.lost_hold)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._last_processed = -math.inf
        self._started_at = None
        self._status = {'enabled': config.enabled, 'running': False, 'tracking': False,
                        'frames': 0, 'detections': 0, 'stale_frames': 0, 'errors': 0,
                        'last_frame_at': None, 'last_detection_at': None,
                        'processing_fps': 0.0, 'last_error': None,
                        'last_inference_ms': None, 'last_result_age_ms': None}

    def _emit(self, kind, **data):
        if self.event:
            try:
                self.event(kind, **data)
            except Exception:
                pass  # Diagnostics must never interrupt motion control.

    def start(self):
        if not self.config.enabled:
            return False
        if self._thread is not None:
            raise RuntimeError('Face tracker cannot be started twice')
        if self.detector is None:
            self.detector = YuNetDetector(self.config)
        self._started_at = self.clock()
        self._thread = threading.Thread(target=self._run, name='reachy-face-tracking', daemon=True)
        self._thread.start()
        return True

    def _lost(self):
        with self._lock:
            was_tracking = self._status['tracking']
            self._status['tracking'] = False
        if was_tracking:
            self.motion.face_lost()
            self._emit('face_tracking', state='lost')

    def _step(self):
        now = self.clock()
        latest = self.camera.latest_frame()
        if latest is None:
            self._lost()
            return
        frame, captured_at = latest
        if not isinstance(captured_at, (int, float)) or not math.isfinite(captured_at):
            self._lost()
            return
        if captured_at > now + .05 or now - captured_at > self.config.max_frame_age:
            with self._lock:
                self._status['stale_frames'] += 1
            self._lost()
            return
        if captured_at <= self._last_processed:
            # A repeated image must not integrate the same face error again.
            return
        self._last_processed = captured_at
        with self._lock:
            self._status['last_frame_at'] = captured_at
            self._status['frames'] += 1
        inference_started = self.clock()
        faces = self.detector.detect(frame)
        finished_at = self.clock()
        with self._lock:
            self._status['last_inference_ms'] = round(max(0, finished_at - inference_started) * 1000, 2)
            self._status['last_result_age_ms'] = round(max(0, finished_at - captured_at) * 1000, 2)
        if self._stop.is_set():
            return
        if finished_at - captured_at > self.config.max_frame_age:
            with self._lock:
                self._status['stale_frames'] += 1
            self._lost()
            return
        selected = self.selector.select(faces, captured_at)
        if selected is None:
            self._lost()
            return
        x, y = selected.center
        with self._lock:
            if self._stop.is_set():
                return
            was_tracking = self._status['tracking']
            accepted = self.motion.set_face_error(2 * x - 1, 2 * y - 1, observed_at=captured_at)
            if accepted is not False:
                self._status.update(tracking=True, last_detection_at=finished_at, last_error=None)
                self._status['detections'] += 1
        if accepted is False:
            # The sender checks freshness again immediately before accepting an
            # error; inference may cross its deadline after our earlier check.
            self._lost()
            return
        if not was_tracking:
            self._emit('face_tracking', state='acquired')

    def _run(self):
        with self._lock:
            self._status['running'] = True
        self._emit('face_tracking', state='ready', fps=self.config.fps,
                   width=self.config.max_width, backend='opencv_cpu')
        deadline = self.clock()
        try:
            while not self._stop.is_set():
                try:
                    self._step()
                except Exception as error:
                    with self._lock:
                        self._status['errors'] += 1
                        previous = self._status['last_error']
                        self._status['last_error'] = type(error).__name__
                    self._lost()
                    if previous != type(error).__name__:
                        self._emit('face_tracking', state='error', error=type(error).__name__)
                now = self.clock()
                with self._lock:
                    duration = now - self._started_at
                    self._status['processing_fps'] = round(max(0, self._status['frames'] - 1) / duration, 2) if duration > 0 else 0.0
                deadline += 1 / self.config.fps
                # Skip missed deadlines instead of issuing a burst of old work.
                if deadline < now:
                    deadline = now + 1 / self.config.fps
                self._stop.wait(max(0, deadline - now))
        finally:
            self._lost()
            with self._lock:
                self._status['running'] = False
            self._emit('face_tracking', state='stopped')

    def snapshot(self):
        with self._lock:
            return dict(self._status)

    def close(self, timeout=2.0):
        self._stop.set()
        self._lost()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0, min(float(timeout), 2.0)))
        return thread is None or not thread.is_alive()
