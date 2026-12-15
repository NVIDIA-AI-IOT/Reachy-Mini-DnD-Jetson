# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wireless transport checks with synthetic PCM and fake robots; no hardware."""
import io
import re
import subprocess
import threading
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from speech import audio
from speech.connection import ReachyConnection, ReachyConnectionError
from speech.wireless import play_wireless, wav_bytes


class Clock:
    def __init__(self):
        self.value = 0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class Daemon:
    mode = 'wireless'

    def __init__(self):
        self.calls = []
        self.on_request = lambda method, path: None

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        self.on_request(method, path)
        if path.endswith('/upload'):
            self.filename = re.search(rb'filename="([^"]+)"', kwargs['data']).group(1).decode()
            return {'status': 'ok', 'path': '/tmp/reachy_mini_sounds/' + self.filename}
        return {'status': 'ok'}


class WirelessPlaybackTests(unittest.TestCase):
    def play(self, daemon=None, cancelled=lambda: False, robot=None, motion=None):
        daemon = daemon or Daemon()
        clock = Clock()
        events = MagicMock()
        sdk = SimpleNamespace(create_head_pose=lambda: 'neutral')
        with patch.dict('sys.modules', {'reachy_mini.utils': sdk}):
            play_wireless(np.zeros(2400), 24000, robot, cancelled, 'game', motion,
                          connection=daemon, emit=events, clock=clock.now, sleep=clock.sleep)
        return daemon, clock, events

    def test_wav_has_original_rate_mono_pcm_and_clamps_peak(self):
        encoded, duration = wav_bytes(np.array([-2., -.5, 0, .5, 2.]), 24000)
        with wave.open(io.BytesIO(encoded), 'rb') as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()),
                             (1, 2, 24000, 5))
            self.assertEqual(np.frombuffer(wav.readframes(5), dtype='<i2').tolist(),
                             [-32767, -16383, 0, 16383, 32767])
        self.assertEqual(duration, 5 / 24000)

    def test_invalid_audio_never_uploads(self):
        for samples, rate in (([], 24000), ([[0]], 24000), ([float('nan')], 24000),
                              ([float('inf')], 24000), ([0], True), ([0], 100),
                              (np.zeros(8000 * 181), 8000)):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                wav_bytes(samples, rate)

    def test_no_motion_still_plays_on_wireless_and_deletes_only_own_file(self):
        daemon, clock, events = self.play()
        self.assertEqual([(m, p) for m, p, _ in daemon.calls], [
            ('POST', '/api/media/sounds/upload'), ('POST', '/api/media/play_sound'),
            ('POST', '/api/media/stop_sound'), ('DELETE', '/api/media/sounds/' + daemon.filename)])
        self.assertEqual(daemon.calls[1][2]['json_body'], {'file': daemon.filename})
        self.assertGreaterEqual(clock.value, .6)
        start = next(c for c in events.call_args_list if c.args[0] == 'audio_start')
        self.assertFalse(start.kwargs['motion'])
        self.assertEqual(start.kwargs['completion'], 'estimated')
        with wave.open(io.BytesIO(daemon.calls[0][2]['data'].split(b'\r\n\r\n', 1)[1].rsplit(b'\r\n--', 1)[0])) as wav:
            self.assertEqual(wav.getnframes(), 2400)

    def test_cancel_before_playback_has_no_network_side_effect(self):
        daemon, _, events = self.play(cancelled=lambda: True)
        self.assertEqual(daemon.calls, [])
        events.assert_not_called()

    def test_reset_during_upload_deletes_upload_without_playing_or_stopping_other_audio(self):
        cancelled = threading.Event()
        daemon = Daemon()
        daemon.on_request = lambda *_: cancelled.set()
        self.play(daemon, cancelled.is_set)
        self.assertEqual([p for _, p, _ in daemon.calls],
                         ['/api/media/sounds/upload', '/api/media/sounds/' + daemon.filename])

    def test_reset_during_motion_stops_audio_and_returns_head_and_antennas_to_rest(self):
        robot = MagicMock()
        motion = MagicMock(active_name='welcoming1')
        motion.evaluate.return_value = ('pose', [1, 2])
        cancelled = threading.Event()
        robot.set_target.side_effect = lambda **_: cancelled.set()
        daemon, clock, events = self.play(cancelled=cancelled.is_set, robot=robot, motion=motion)
        robot.set_target.assert_called_once_with(head='pose', antennas=[1, 2])
        self.assertLess(clock.value, .1)
        self.assertEqual(daemon.calls[-2][1], '/api/media/stop_sound')
        self.assertEqual(robot.goto_target.call_args.kwargs['head'], 'neutral')
        end = next(c for c in events.call_args_list if c.args[0] == 'audio_end')
        self.assertTrue(end.kwargs['cancelled'])

    def test_uncertain_play_request_still_attempts_stop_and_cleanup(self):
        daemon = Daemon()
        def fail(method, path):
            if path.endswith('/play_sound'):
                raise ReachyConnectionError('timeout after delivery')
        daemon.on_request = fail
        with self.assertRaisesRegex(ReachyConnectionError, 'timeout'):
            self.play(daemon)
        self.assertEqual([p for _, p, _ in daemon.calls][-2:],
                         ['/api/media/stop_sound', '/api/media/sounds/' + daemon.filename])

    def test_forged_upload_path_is_never_played_or_deleted(self):
        daemon = Daemon()
        request = daemon.request
        def forged(method, path, **kwargs):
            result = request(method, path, **kwargs)
            if path.endswith('/upload'):
                result['path'] = '/etc/private.wav'
            return result
        daemon.request = forged
        with self.assertRaisesRegex(RuntimeError, 'unexpected sound path'):
            self.play(daemon)
        self.assertEqual(len(daemon.calls), 2)
        self.assertEqual(daemon.calls[-1][1], '/api/media/sounds/' + daemon.filename)

    def test_stop_network_error_does_not_skip_neutral_or_delete(self):
        daemon = Daemon()
        def fail(method, path):
            if path.endswith('/stop_sound'):
                raise ReachyConnectionError('network lost')
        daemon.on_request = fail
        robot = MagicMock()
        _, _, events = self.play(daemon, robot=robot)
        robot.goto_target.assert_called_once()
        self.assertEqual(daemon.calls[-1][0], 'DELETE')
        self.assertIn('audio_stop_error', [c.args[0] for c in events.call_args_list])


class _WirelessOutputTestCase(unittest.TestCase):
    def setUp(self):
        # Missing preferences select Reachy without reading or changing the live demo.
        preferences = TemporaryDirectory()
        self.addCleanup(preferences.cleanup)
        selection = patch('speech.output.SELECTION_PATH',
                          Path(preferences.name) / 'audio-output.json')
        selection.start()
        self.addCleanup(selection.stop)


class WirelessVolumeTests(_WirelessOutputTestCase):
    def setUp(self):
        super().setUp()
        self.environment = patch.dict('os.environ', {
            'DND_REACHY_MODE': 'wireless', 'DND_REACHY_HOST': 'robot.local',
            'DND_REACHY_PORT': '8000', 'DND_SPEECH_PYTHON': '/tmp/wireless/bin/python'})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_read_targets_configured_daemon_and_never_local_mixer(self):
        with patch.object(ReachyConnection, 'request', return_value={'volume': 63}) as request, \
             patch('speech.audio._pactl') as pactl:
            self.assertEqual(audio.get_state(), {'available': True, 'volume': 63, 'muted': False})
        request.assert_called_once_with('GET', '/api/volume/current', timeout=2)
        pactl.assert_not_called()

    def test_write_uses_isolated_sdk_without_shell_or_rest_test_sound(self):
        with patch('speech.audio.subprocess.run') as run, \
             patch.object(ReachyConnection, 'request', return_value={'volume': 0}) as request, \
             patch('speech.audio._pactl') as pactl:
            self.assertEqual(audio.set_volume(0), {'available': True, 'volume': 0, 'muted': True})
        self.assertEqual(run.call_args.args[0],
                         ['/tmp/wireless/bin/python', '-m', 'speech.wireless_control', '--volume', '0'])
        self.assertEqual(run.call_args.kwargs['timeout'], 8)
        self.assertNotIn('shell', run.call_args.kwargs)
        self.assertEqual(run.call_args.kwargs['env']['DND_REACHY_HOST'], 'robot.local')
        request.assert_called_once_with('GET', '/api/volume/current', timeout=2)
        pactl.assert_not_called()

    def test_invalid_volume_never_launches_sdk_or_network(self):
        with patch('speech.audio.subprocess.run') as run, patch.object(ReachyConnection, 'request') as request:
            for value in (True, -1, 101, '50', None):
                with self.assertRaises(audio.AudioError):
                    audio.set_volume(value)
            run.assert_not_called()
            request.assert_not_called()

    def test_failed_network_or_sdk_does_not_fall_back_to_usb_or_leak_output(self):
        with patch('speech.audio._pactl') as pactl:
            with patch.object(ReachyConnection, 'request', side_effect=ReachyConnectionError('private address')):
                with self.assertRaises(audio.AudioError) as error:
                    audio.get_state()
                self.assertNotIn('private address', str(error.exception))
            with patch('speech.audio.subprocess.run', side_effect=subprocess.TimeoutExpired('private args', 8)):
                with self.assertRaises(audio.AudioError) as error:
                    audio.set_volume(30)
                self.assertNotIn('private args', str(error.exception))
            pactl.assert_not_called()

    def test_volume_readback_must_be_a_valid_integer(self):
        for payload in ({'volume': True}, {'volume': 150}, {'volume': '50'}, [], {}):
            with patch.object(ReachyConnection, 'request', return_value=payload), self.assertRaises(audio.AudioError):
                audio.get_state()

class WirelessWorkerTests(_WirelessOutputTestCase):
    def ready_status(self):
        return [
            {'robot_name': 'reachy_mini', 'state': 'running', 'wireless_version': True,
             'simulation_enabled': False, 'mockup_sim_enabled': False, 'backend_status': {}},
            {'available': True, 'released': False, 'no_media': False},
            {'version': '1.11.0', 'source': 'pypi'},
        ]

    def test_audio_only_worker_validates_target_then_uses_remote_playback_without_motor_client(self):
        from speech.scripts import worker
        commands = worker.Commands()
        commands.accept({'cmd': 'cancel', 'session_id': 'game'})
        commands.accept({'cmd': 'say', 'session_id': 'game', 'text': 'Welcome.'})
        def played(*args, **kwargs):
            self.assertIsNone(args[2])  # robot
            self.assertIsNone(args[5])  # motion
            self.assertEqual(kwargs['connection'].host, 'robot.local')
            commands.stopping = True
        with patch.dict('os.environ', {'DND_REACHY_MODE': 'wireless', 'DND_REACHY_HOST': 'robot.local'}), \
             patch('sys.argv', ['worker', '--no-motion']), \
             patch.object(worker, 'Commands', return_value=commands), \
             patch.object(worker.threading, 'Thread'), patch.object(worker.signal, 'signal'), \
             patch.object(worker, 'load_tts', return_value=(SimpleNamespace(voices=['bm_george']), 'CPUExecutionProvider')), \
             patch.object(worker, 'synthesize', return_value=(np.zeros(2400), 24000)), \
             patch.object(worker, 'connect_robot') as connect, patch.object(worker, 'play') as usb, \
             patch('speech.wireless_control.check_sdk', return_value='1.11.0'), \
             patch.object(ReachyConnection, 'request', side_effect=self.ready_status()) as request, \
             patch('speech.wireless.play_wireless', side_effect=played) as play:
            worker.main()
        connect.assert_not_called()
        usb.assert_not_called()
        play.assert_called_once()
        self.assertEqual([c.args for c in request.call_args_list], [
            ('GET', '/api/daemon/status'), ('GET', '/api/media/status'), ('GET', '/api/update/install-source')])

    def test_wrong_daemon_fails_before_loading_model_or_touching_motors(self):
        from speech.scripts import worker
        statuses = self.ready_status()
        statuses[0]['wireless_version'] = False
        with patch.dict('os.environ', {'DND_REACHY_MODE': 'wireless'}), \
             patch('sys.argv', ['worker']), patch.object(worker.threading, 'Thread'), \
             patch.object(worker.signal, 'signal'), patch.object(worker, 'load_tts') as tts, \
             patch.object(worker, 'connect_robot') as connect, patch('speech.wireless_control.check_sdk', return_value='1.11.0'), \
             patch.object(ReachyConnection, 'request', side_effect=statuses), \
             self.assertRaises(ReachyConnectionError):
            worker.main()
        tts.assert_not_called()
        connect.assert_not_called()

    def test_wireless_speech_process_has_direct_target_and_upload_cleanup_grace(self):
        from tests.test_speech_reliability import fake_speech
        with patch.dict('os.environ', {'DND_REACHY_MODE': 'wireless', 'DND_REACHY_HOST': 'robot.local',
                                     'HTTP_PROXY': 'http://unused.invalid', 'no_proxy': 'localhost'}), \
             fake_speech() as (speech, process):
            self.assertEqual(speech._shutdown_timeout, 14)
            speech.close()
            process.wait.assert_called_once_with(timeout=14)


    def test_19_startup_checks_matching_sdk_before_loading_tts(self):
        from speech.scripts import worker
        for sdk_version, loads in (('1.9.0', True), ('1.11.0', False)):
            commands = worker.Commands()
            commands.stopping = True
            statuses = self.ready_status()[:2]
            statuses[0]['version'] = '1.9.0'
            with self.subTest(sdk=sdk_version), \
                    patch.dict('os.environ', {'DND_REACHY_MODE': 'wireless', 'DND_REACHY_HOST': 'robot.local'}), \
                    patch('sys.argv', ['worker', '--no-motion']), \
                    patch.object(worker, 'Commands', return_value=commands), \
                    patch.object(worker.threading, 'Thread'), patch.object(worker.signal, 'signal'), \
                    patch.object(worker, 'selection_id', return_value='reachy'), \
                    patch.object(worker, 'load_tts', return_value=(SimpleNamespace(voices=['bm_george']), 'CPUExecutionProvider')) as tts, \
                    patch.object(worker, 'connect_robot') as robot, \
                    patch.object(worker, 'event'), \
                    patch('speech.wireless_control.check_sdk', return_value=sdk_version), \
                    patch.object(ReachyConnection, 'request', side_effect=statuses) as request:
                if loads:
                    worker.main()
                    tts.assert_called_once()
                else:
                    with self.assertRaises(ReachyConnectionError):
                        worker.main()
                    tts.assert_not_called()
                robot.assert_not_called()
            self.assertEqual([c.args for c in request.call_args_list],
                             [('GET', '/api/daemon/status'), ('GET', '/api/media/status')])


if __name__ == '__main__':
    unittest.main()
