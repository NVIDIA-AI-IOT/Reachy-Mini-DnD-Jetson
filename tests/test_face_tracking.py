# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""CPU tracking contracts using synthetic boxes; no model, camera, or robot."""
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from speech.face_tracking import FaceBox, FaceSelector, FaceTracker, FaceTrackingConfig, YuNetDetector


def face(x=.4, y=.3, width=.2, height=.3, confidence=.9):
    return FaceBox(x, y, width, height, confidence)


def config(**values):
    return FaceTrackingConfig(enabled=True, model_path='/local/installed.onnx', **values)


class FaceConfigTests(unittest.TestCase):
    def test_default_is_off_and_does_not_require_detector_or_model(self):
        settings = FaceTrackingConfig.from_env({})
        tracker = FaceTracker(Mock(), Mock(), settings)
        self.assertFalse(tracker.start())
        self.assertTrue(tracker.close())
        self.assertIsNone(tracker.detector)
        tracker.camera.latest_frame.assert_not_called()
        tracker.motion.face_lost.assert_not_called()

    def test_disabled_ignores_unused_invalid_model_and_detector_settings(self):
        settings = FaceTrackingConfig.from_env({'DND_FACE_TRACKING': '0', 'DND_FACE_MODEL_PATH': '/missing',
                                                'DND_FACE_FPS': 'invalid', 'DND_FACE_WIDTH': 'invalid'})
        self.assertFalse(settings.enabled)
        self.assertEqual(settings.model_path, '')

    def test_opt_in_bounded_config(self):
        settings = FaceTrackingConfig.from_env({'DND_FACE_TRACKING': '1', 'DND_FACE_MODEL_PATH': '/local/yunet.onnx'})
        self.assertEqual((settings.fps, settings.max_width, settings.confidence), (10, 320, .7))
        for fields in ({'fps': 11}, {'fps': float('nan')}, {'fps': 0}, {'max_width': 641},
                       {'max_width': 32}, {'confidence': float('inf')}, {'lost_hold': -1}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                config(**fields)
        with self.assertRaises(ValueError):
            FaceTrackingConfig.from_env({'DND_FACE_TRACKING': '1'})
        with self.assertRaises(ValueError):
            FaceTrackingConfig.from_env({'DND_FACE_TRACKING': 'sometimes'})


class FaceSelectorTests(unittest.TestCase):
    def test_initial_confidence_then_sticky_geometric_match(self):
        selector = FaceSelector()
        first = face(.1, confidence=.93)
        other = face(.7, confidence=.89)
        self.assertEqual(selector.select([other, first], 1), first)
        moved = face(.12, confidence=.75)
        stronger_other = face(.7, confidence=.99)
        self.assertEqual(selector.select([stronger_other, moved], 1.2), moved)

    def test_missing_target_holds_before_reacquiring_distant_face(self):
        selector = FaceSelector(lost_hold=1)
        initial, other = face(.1), face(.7, confidence=.99)
        selector.select([initial], 10)
        self.assertIsNone(selector.select([other], 10.2))
        self.assertIsNone(selector.select([], 10.8))
        self.assertEqual(selector.select([other], 11.01), other)

    def test_target_returning_during_hold_wins_over_new_face(self):
        selector = FaceSelector()
        first = face(.1)
        selector.select([first], 0)
        self.assertIsNone(selector.select([], .2))
        self.assertEqual(selector.select([face(.7, confidence=.99), first], .4), first)

    def test_bad_boxes_and_low_confidence_never_form_a_target(self):
        selector = FaceSelector()
        invalid = [face(confidence=.69), face(x=float('nan')), face(width=-1),
                   face(x=.9, width=.4), face(confidence=1.2), object()]
        self.assertIsNone(selector.select(invalid, 1))
        self.assertIsNone(selector.target)

    def test_small_nonoverlap_motion_can_use_nearby_similar_size(self):
        selector = FaceSelector()
        selector.select([face(.2, width=.04, height=.04)], 1)
        shifted = face(.245, width=.04, height=.04)
        self.assertEqual(selector.select([shifted], 1.2), shifted)
        self.assertIsNone(selector.select([face(.26, width=.3, height=.3)], 1.4))


class YuNetDetectorTests(unittest.TestCase):
    def test_explicit_cpu_backend_thread_limit_and_bounded_resize(self):
        model = self.enterContext(tempfile.TemporaryDirectory())
        model_path = Path(model) / 'model.onnx'
        model_path.write_bytes(b'fixture')
        settings = FaceTrackingConfig(enabled=True, model_path=str(model_path))
        backend = Mock()
        # Normal box, clipped left-edge box, and malformed rows/coordinates.
        backend.detect.return_value = (1, [
            [80, 60, 80, 60] + [0] * 10 + [.9],
            [-10, 10, 50, 40] + [0] * 10 + [.8],
            [float('nan'), 0, 10, 10] + [0] * 10 + [.9],
            [10, 10, -1, 10] + [0] * 10 + [.9],
            [1, 2],
        ])
        small = SimpleNamespace(shape=(240, 320, 3))
        cv2 = SimpleNamespace(setNumThreads=Mock(), INTER_AREA=3, resize=Mock(return_value=small),
                              FaceDetectorYN=SimpleNamespace(create=Mock(return_value=backend)),
                              dnn=SimpleNamespace(DNN_BACKEND_OPENCV=3, DNN_TARGET_CPU=0))
        with patch.dict('sys.modules', {'cv2': cv2}):
            detector = YuNetDetector(settings)
        original = SimpleNamespace(shape=(960, 1280, 3))
        boxes = detector.detect(original)
        cv2.setNumThreads.assert_called_once_with(1)
        cv2.FaceDetectorYN.create.assert_called_once_with(str(model_path), '', (320, 240), .7, .3, 100, 3, 0)
        cv2.resize.assert_called_once_with(original, (320, 240), interpolation=3)
        backend.setInputSize.assert_called_once_with((320, 240))
        self.assertEqual(boxes[0], FaceBox(.25, .25, .25, .25, .9))
        self.assertEqual(boxes[1].x, 0)
        self.assertEqual(len(boxes), 2)

    def test_missing_model_fails_without_network_or_cv2_import(self):
        with patch.dict('sys.modules', {'cv2': None}), self.assertRaisesRegex(ValueError, 'locally'):
            YuNetDetector(config())


class FaceTrackerTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        self.frame = object()
        self.camera = Mock()
        self.camera.latest_frame.return_value = (self.frame, self.now)
        self.detector = Mock()
        self.detector.detect.return_value = [face(.6, .2)]
        self.motion = Mock()
        self.events = Mock()
        self.tracker = FaceTracker(self.camera, self.motion, config(), detector=self.detector,
                                   event=self.events, clock=lambda: self.now)

    def test_normalized_error_and_duplicate_frame_never_integrated_twice(self):
        self.tracker._step()
        self.motion.set_face_error.assert_called_once()
        args, kwargs = self.motion.set_face_error.call_args
        self.assertAlmostEqual(args[0], .4)
        self.assertAlmostEqual(args[1], -.3)
        self.assertEqual(kwargs, {'observed_at': 10})
        self.now += .2
        self.tracker._step()
        self.detector.detect.assert_called_once_with(self.frame)
        self.motion.set_face_error.assert_called_once()
        status = self.tracker.snapshot()
        self.assertTrue(status['tracking'])
        self.assertEqual(status['last_frame_at'], 10)
        self.assertNotIn('face', status)
        self.assertNotIn('frame', status)

    def test_sender_rejecting_target_does_not_report_tracking_or_new_detection(self):
        self.tracker._step()
        self.motion.set_face_error.return_value = False
        self.now += .2
        self.camera.latest_frame.return_value = (object(), self.now)
        self.tracker._step()
        status = self.tracker.snapshot()
        self.assertFalse(status['tracking'])
        self.assertEqual(status['detections'], 1)
        self.assertEqual(status['last_detection_at'], 10)
        self.motion.face_lost.assert_called_once()

    def test_stale_or_invalid_time_never_causes_detector_or_motion_update(self):
        for stamp in (self.now - 1, self.now + 1, float('nan'), None):
            with self.subTest(stamp=stamp):
                self.camera.latest_frame.return_value = (self.frame, stamp)
                self.tracker._step()
        self.detector.detect.assert_not_called()
        self.motion.set_face_error.assert_not_called()

    def test_stale_repeated_frame_releases_tracking_without_new_error(self):
        self.tracker._step()
        self.now += 1
        self.tracker._step()
        self.assertFalse(self.tracker.snapshot()['tracking'])
        self.motion.face_lost.assert_called_once()
        self.motion.set_face_error.assert_called_once()

    def test_out_of_order_fresh_frame_is_not_reprocessed(self):
        self.tracker._step()
        self.camera.latest_frame.return_value = (object(), 9.9)
        self.now += .1
        self.tracker._step()
        self.detector.detect.assert_called_once()

    def test_latency_separates_inference_from_transport_and_scheduling(self):
        self.camera.latest_frame.return_value = (self.frame, self.now - .08)
        def detect(_):
            self.now += .02
            return [face()]
        self.detector.detect.side_effect = detect
        self.tracker._step()
        status = self.tracker.snapshot()
        self.assertAlmostEqual(status['last_inference_ms'], 20)
        self.assertAlmostEqual(status['last_result_age_ms'], 100)
        self.assertTrue(status['tracking'])

    def test_detection_too_slow_never_applies_old_target(self):
        def detect(_):
            self.now += 1
            return [face()]
        self.detector.detect.side_effect = detect
        self.tracker._step()
        self.motion.set_face_error.assert_not_called()
        self.assertEqual(self.tracker.snapshot()['stale_frames'], 1)

    def test_lost_face_stops_tracking_and_holds_before_other_target(self):
        self.tracker._step()
        self.now += .2
        self.camera.latest_frame.return_value = (object(), self.now)
        self.detector.detect.return_value = [face(.05, confidence=.99)]
        self.tracker._step()
        self.motion.set_face_error.assert_called_once()
        self.motion.face_lost.assert_called_once()
        self.assertFalse(self.tracker.snapshot()['tracking'])

    def test_thread_rate_limit_latest_only_and_clean_close(self):
        captured = []
        camera = Mock()
        def latest():
            captured.append(time.monotonic())
            return object(), captured[-1]
        camera.latest_frame.side_effect = latest
        detector = Mock()
        processed = threading.Event()
        def detect(_):
            if len(captured) >= 3:
                processed.set()
            return [face()]
        detector.detect.side_effect = detect
        tracker = FaceTracker(camera, self.motion, config(fps=10), detector=detector)
        self.assertTrue(tracker.start())
        self.assertTrue(processed.wait(2))
        self.assertTrue(tracker.close())
        self.assertFalse(tracker.snapshot()['running'])
        self.assertTrue(all(b - a >= .08 for a, b in zip(captured, captured[1:])))
        camera.close.assert_not_called()
        self.motion.close.assert_not_called()

    def test_close_is_bounded_and_slow_detection_cannot_apply_after_stop(self):
        entered, release = threading.Event(), threading.Event()
        camera = Mock()
        camera.latest_frame.side_effect = lambda: (object(), time.monotonic())
        detector = Mock()
        def detect(_):
            entered.set()
            release.wait(2)
            return [face()]
        detector.detect.side_effect = detect
        tracker = FaceTracker(camera, self.motion, config(), detector=detector)
        tracker.start()
        try:
            self.assertTrue(entered.wait(1))
            started = time.monotonic()
            self.assertFalse(tracker.close(timeout=.01))
            self.assertLess(time.monotonic() - started, .2)
        finally:
            release.set()
            self.assertTrue(tracker.close())
        self.motion.set_face_error.assert_not_called()

    def test_error_metadata_is_bounded_and_contains_no_exception_payload(self):
        camera = Mock()
        camera.latest_frame.side_effect = ValueError('private frame contents must not be logged')
        events = Mock()
        tracker = FaceTracker(camera, self.motion, config(), detector=self.detector, event=events)
        tracker.start()
        deadline = time.monotonic() + 1
        while tracker.snapshot()['errors'] == 0 and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(tracker.close())
        self.assertEqual(tracker.snapshot()['last_error'], 'ValueError')
        self.assertNotIn('private', str(events.call_args_list))


if __name__ == '__main__':
    unittest.main()
