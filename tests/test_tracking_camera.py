# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Camera transport boundaries with no robot, GStreamer, or image persistence."""
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from speech.connection import ReachyConnection
from speech.face_tracking import FaceTrackingConfig
from speech.tracking_camera import WirelessTrackingCamera, _GstVideoSession, _producer, _receive_only_answer, _video_transform


CONNECTION = ReachyConnection('wireless', '10.42.0.1', 8000)


class CameraTests(unittest.TestCase):
    def test_config_contract_and_bounds(self):
        config = FaceTrackingConfig.from_env({'DND_FACE_TRACKING': '1', 'DND_FACE_MODEL_PATH': '/local/model.onnx'})
        camera = WirelessTrackingCamera(CONNECTION, width=config.max_width, fps=config.fps)
        self.assertEqual((camera.width, camera.fps), (320, 10))
        camera = WirelessTrackingCamera(CONNECTION, width=321, fps=4.2)
        self.assertEqual((camera.width, camera.fps), (320, 5))
        for invalid in (True, float('nan'), float('inf'), 0, 10.1, '5'):
            with self.subTest(fps=invalid), self.assertRaises(ValueError):
                WirelessTrackingCamera(CONNECTION, fps=invalid)
        for invalid in (True, 159, 641, 320.):
            with self.subTest(width=invalid), self.assertRaises(ValueError):
                WirelessTrackingCamera(CONNECTION, width=invalid)
        with self.assertRaises(ValueError):
            WirelessTrackingCamera(ReachyConnection('usb', '127.0.0.1', 8000))

    def test_latest_only_monotonic_and_stale_frames(self):
        camera = WirelessTrackingCamera(CONNECTION)
        first, second = np.zeros((2, 4, 3), np.uint8), np.ones((2, 4, 3), np.uint8)
        with patch('speech.tracking_camera.time.monotonic', return_value=100.):
            camera._publish(first, 99.7)
            camera._publish(second, 99.8)
            camera._publish(first, 99.6)
            self.assertIs(camera.latest_frame()[0], second)
            self.assertEqual(camera.latest_frame()[1], 99.8)
            self.assertFalse(second.flags.writeable)
            self.assertEqual(camera.snapshot()['frames'], 2)
        with patch('speech.tracking_camera.time.monotonic', return_value=100.6):
            self.assertIsNone(camera.latest_frame())

    def test_invalid_and_late_frames_cannot_reopen_closed_camera(self):
        camera = WirelessTrackingCamera(CONNECTION)
        with patch('speech.tracking_camera.time.monotonic', return_value=100.):
            for timestamp in (float('nan'), float('inf'), 102.):
                camera._publish(np.zeros((2, 4, 3), np.uint8), timestamp)
            camera._publish(np.zeros((2, 4), np.uint8), 100.)
            self.assertIsNone(camera.latest_frame())
            camera.close()
            camera._publish(np.zeros((2, 4, 3), np.uint8), 100.)
            self.assertIsNone(camera.latest_frame())

    def test_start_is_nonblocking_idempotent_and_close_clears_frame(self):
        entered, release = threading.Event(), threading.Event()
        def receive(stop, publish):
            entered.set()
            publish(np.ones((2, 4, 3), np.uint8), time.monotonic())
            release.wait(2)
            publish(np.ones((2, 4, 3), np.uint8), time.monotonic())
        session = Mock(run=receive)
        camera = WirelessTrackingCamera(CONNECTION)
        try:
            with patch('speech.tracking_camera._GstVideoSession', return_value=session) as factory:
                before = time.monotonic()
                camera.start()
                self.assertLess(time.monotonic() - before, .2)
                self.assertTrue(entered.wait(.5))
                camera.start()
                self.assertEqual(factory.call_count, 1)
                before = time.monotonic()
                camera.close(timeout=.02)
                self.assertLess(time.monotonic() - before, .2)
                self.assertIsNone(camera.latest_frame())
                release.set()
                camera.close(timeout=.5)
                self.assertEqual(camera.snapshot()['state'], 'stopped')
                self.assertIsNone(camera.latest_frame())
        finally:
            release.set()
            camera.close()

    def test_failed_feed_clears_frame_and_reconnects_without_overlapping_readers(self):
        retried = threading.Event()
        active, max_active = 0, 0
        def broken(stop, publish):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            publish(np.ones((2, 4, 3), np.uint8), time.monotonic())
            active -= 1
            raise RuntimeError('Camera disconnected.')
        def recovered(stop, publish):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            publish(np.ones((2, 4, 3), np.uint8), time.monotonic())
            retried.set()
            stop.wait(2)
            active -= 1
        camera = WirelessTrackingCamera(CONNECTION, event=Mock(side_effect=RuntimeError('optional observer')))
        try:
            with patch('speech.tracking_camera._GstVideoSession', side_effect=[Mock(run=broken), Mock(run=recovered)]):
                camera.start()
                self.assertTrue(retried.wait(1.8))
                self.assertEqual(max_active, 1)
                self.assertEqual(camera.snapshot()['reconnects'], 1)
                self.assertIsNone(camera.last_error)
                self.assertIsNotNone(camera.latest_frame())
                camera.close()
        finally:
            camera.close()

    def test_discovery_requires_one_recognized_producer(self):
        peer = {'id': 'camera', 'meta': {'name': 'reachymini'}}
        self.assertEqual(_producer({'producers': [peer]}), 'camera')
        for invalid in ({}, {'producers': []}, {'producers': [peer, peer]},
                        {'producers': [{'id': 'other', 'meta': {'name': 'other'}}]}):
            with self.subTest(message=invalid), self.assertRaises(RuntimeError):
                _producer(invalid)

    def test_answer_never_negotiates_outgoing_media(self):
        answer = 'v=0\r\nm=video 9 RTP 97\r\na=recvonly\r\nm=audio 9 RTP 100\r\na=recvonly\r\n'
        self.assertEqual(_receive_only_answer(answer), answer)
        for direction in ('a=sendonly', 'a=sendrecv'):
            with self.assertRaisesRegex(RuntimeError, 'outgoing'):
                _receive_only_answer(answer.replace('a=recvonly', direction))
        with self.assertRaisesRegex(RuntimeError, 'no video'):
            _receive_only_answer('v=0\r\nm=audio 9 RTP 100\r\na=recvonly\r\n')

    def test_signaling_backlog_is_bounded(self):
        session = _GstVideoSession('robot', 320, 5)
        for i in range(200):
            session._enqueue('ice', i)
        self.assertEqual(session._events.qsize(), 128)
        self.assertTrue(session._overflow.is_set())
        session._closing = True
        session._events.get_nowait()
        session._enqueue('ice', 201)
        self.assertEqual(session._events.qsize(), 127)

    def test_native_yuv_frames_are_rate_limited_scaled_and_converted(self):
        # Synthetic decoded video only: never opens a camera or audio device.
        try:
            import gi
            gi.require_version('Gst', '1.0')
            from gi.repository import Gst
        except (ImportError, ValueError):
            self.skipTest('Optional GStreamer bindings unavailable')
        Gst.init(None)
        if any(not Gst.ElementFactory.find(name) for name in
               ('videotestsrc', 'videorate', 'videoscale', 'videoconvert', 'appsink')):
            self.skipTest('Optional GStreamer video plugins unavailable')
        pipeline = Gst.parse_launch(
            'videotestsrc num-buffers=30 ! '
            'video/x-raw,format=I420,width=1280,height=720,framerate=30/1 ! '
            + _video_transform(320, 10) + ' ! appsink name=frames sync=false')
        sink = pipeline.get_by_name('frames')
        samples = []
        try:
            pipeline.set_state(Gst.State.PLAYING)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                sample = sink.emit('try-pull-sample', 100_000_000)
                if sample is not None:
                    samples.append(sample)
                elif sink.get_property('eos'):
                    break
            self.assertTrue(sink.get_property('eos'))
            self.assertGreaterEqual(len(samples), 9)
            self.assertLessEqual(len(samples), 11)
            for sample in samples:
                caps = sample.get_caps()
                structure = caps.get_structure(0)
                self.assertEqual(structure.get_value('width'), 320)
                self.assertEqual(structure.get_value('height'), 180)
                self.assertEqual(structure.get_value('format'), 'BGR')
                self.assertEqual(sample.get_buffer().get_size(), 320 * 180 * 3)
            self.assertIsNone(pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR))
        finally:
            pipeline.set_state(Gst.State.NULL)

    def frame_session(self, *, pts=1_900_000_000, width=3, height=2):
        data = bytearray(range(24))
        buffer = Mock(pts=pts)
        buffer.map.return_value = (True, SimpleNamespace(data=data))
        structure = Mock()
        structure.get_value.side_effect = {'width': width, 'height': height}.__getitem__
        sample = Mock()
        sample.get_caps.return_value.get_structure.return_value = structure
        sample.get_buffer.return_value = buffer
        session = _GstVideoSession('robot', 320, 5)
        session.Gst = SimpleNamespace(MapFlags=SimpleNamespace(READ=1), SECOND=1_000_000_000,
                                      CLOCK_TIME_NONE=2**64 - 1)
        session.pipeline = Mock()
        session.pipeline.get_clock.return_value.get_time.return_value = 2_000_000_000
        session.pipeline.get_base_time.return_value = 0
        session._sink = Mock()
        session._sink.emit.return_value = sample
        return session, data, buffer

    def test_padded_frame_is_owned_and_pts_age_preserved(self):
        session, data, buffer = self.frame_session()
        with patch('speech.tracking_camera.time.monotonic', return_value=100.):
            frame, captured_at = session._frame()
        self.assertAlmostEqual(captured_at, 99.9)
        self.assertEqual(frame.shape, (2, 3, 3))
        self.assertEqual(frame[1, 0, 0], 12)
        data[12] = 255
        self.assertEqual(frame[1, 0, 0], 12)
        buffer.unmap.assert_called_once()

    def test_stale_or_untimestamped_native_buffer_is_never_freshened(self):
        for pts in (0, 2**64 - 1):
            session, _, buffer = self.frame_session(pts=pts)
            self.assertIsNone(session._frame())
            buffer.map.assert_not_called()

    def test_bad_native_layout_unmaps_before_failure(self):
        session, _, buffer = self.frame_session(width=5)
        with self.assertRaisesRegex(RuntimeError, 'layout'):
            session._frame()
        buffer.unmap.assert_called_once()


if __name__ == '__main__':
    unittest.main()
