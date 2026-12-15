# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Worker tracking lifecycle: no extra owner and speech survives camera failure."""
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from speech.tracking_runtime import TrackingRuntime, TrackingShutdownError, start_tracking


class TrackingRuntimeTests(unittest.TestCase):
    def test_disabled_tracking_does_not_load_camera_or_motion_runtime(self):
        with patch.dict('os.environ', {'DND_FACE_TRACKING': '0'}, clear=True), \
             patch.dict(sys.modules, {'speech.tracking_camera': None,
                                      'speech.tracking_motion': None}):
            self.assertIsNone(start_tracking(Mock(), SimpleNamespace(mode='wireless'), Mock()))

    def test_failed_camera_start_stops_shared_writer_before_speech_fallback(self):
        sequence = []
        raw_robot, motion, camera, tracker, emit = [Mock() for _ in range(5)]
        camera.start.side_effect = RuntimeError('Camera unavailable')
        for name, component in [('motion', motion), ('camera', camera), ('tracker', tracker)]:
            component.close.side_effect = lambda label=name: sequence.append(label)
        with patch.dict('os.environ', {'DND_FACE_TRACKING': '1',
                                      'DND_FACE_MODEL_PATH': '/tmp/local.onnx'}, clear=True), \
             patch.dict(sys.modules, {
                 'speech.tracking_motion': SimpleNamespace(TrackingMotionController=Mock(return_value=motion)),
                 'speech.tracking_camera': SimpleNamespace(WirelessTrackingCamera=Mock(return_value=camera)),
             }), patch('speech.face_tracking.FaceTracker', return_value=tracker), \
             patch('speech.tracking_runtime._write_status'):
            self.assertIsNone(start_tracking(raw_robot, SimpleNamespace(mode='wireless'), emit))
        motion.start.assert_called_once()
        tracker.start.assert_not_called()
        self.assertEqual(sequence, ['tracker', 'camera', 'motion'])
        raw_robot.close.assert_not_called()
        self.assertTrue(any(call.args[0] == 'tracking_error' for call in emit.call_args_list))

    def test_shutdown_stops_producers_then_writer_but_leaves_robot_to_worker(self):
        sequence = []
        motion, camera, tracker = [Mock() for _ in range(3)]
        for name, component in [('tracker', tracker), ('camera', camera), ('motion', motion)]:
            component.close.side_effect = lambda label=name: sequence.append(label)
        runtime = TrackingRuntime(motion, camera, tracker, Mock())
        with patch('speech.tracking_runtime._write_status'):
            runtime.close()
            runtime.close()
        self.assertEqual(sequence, ['tracker', 'camera', 'motion'])
        self.assertFalse(runtime.snapshot()['running'])

    def test_writer_shutdown_failure_forbids_direct_motion_fallback(self):
        motion, camera, tracker = [Mock() for _ in range(3)]
        motion.close.side_effect = RuntimeError('Sender still alive')
        runtime = TrackingRuntime(motion, camera, tracker, Mock())
        with patch('speech.tracking_runtime._write_status'):
            with self.assertRaises(TrackingShutdownError):
                runtime.close()
            with self.assertRaises(TrackingShutdownError):
                runtime.close()

    def test_camera_cleanup_failure_does_not_leave_motor_writer_running(self):
        motion, camera, tracker, emit = [Mock() for _ in range(4)]
        camera.close.side_effect = RuntimeError('Video close failed')
        runtime = TrackingRuntime(motion, camera, tracker, emit)
        with patch('speech.tracking_runtime._write_status'):
            runtime.close()
        motion.close.assert_called_once()
        emit.assert_any_call('tracking_stop_error', component='camera', error='Video close failed')


if __name__ == '__main__':
    unittest.main()
