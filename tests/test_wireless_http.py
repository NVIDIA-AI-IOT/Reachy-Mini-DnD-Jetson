# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Real HTTP/WAV transport on loopback; no robot, SDK, model, or audio device."""
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import re
import threading
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from speech import audio
from speech.connection import ReachyConnection, validate_wireless_daemon
from speech.wireless import play_wireless


class DaemonFixture:
    """Only the documented 1.11.0 routes needed for one uploaded sound."""
    def __init__(self):
        self.calls = []
        self.files = {'other-app.wav': b'do not delete'}
        self.upload = None
        self.playing = None
        self.stop_count = 0
        self.volume = 47
        self.cancel_after_upload = None
        self.cancel_after_play = None
        self.reject_play = False
        self.daemon = {'robot_name': 'reachy_mini', 'state': 'running', 'wireless_version': True,
                       'simulation_enabled': False, 'mockup_sim_enabled': False,
                       'no_media': False, 'media_released': False, 'backend_status': {}}

    def dispatch(self, method, path, headers, body):
        self.calls.append((method, path))
        if method == 'GET':
            data = {'/api/daemon/status': self.daemon,
                    '/api/media/status': {'available': True, 'released': False, 'no_media': False},
                    '/api/update/install-source': {'version': '1.11.0', 'source': 'pypi'},
                    '/api/volume/current': {'volume': self.volume}}
            return (200, data[path]) if path in data else (404, {'detail': 'unknown route'})
        if method == 'POST' and path == '/api/media/sounds/upload':
            message = BytesParser(policy=policy.default).parsebytes(
                ('Content-Type: ' + headers.get('Content-Type', '') + '\r\nMIME-Version: 1.0\r\n\r\n').encode() + body)
            parts = list(message.iter_parts())
            if len(parts) != 1:
                return 400, {'detail': 'exactly one upload is required'}
            part = parts[0]
            filename = part.get_filename()
            if (part.get_param('name', header='content-disposition') != 'file'
                    or part.get_content_type() != 'audio/wav'
                    or not filename or not re.fullmatch(r'reachy-dnd-[0-9a-f]{32}\.wav', filename)):
                return 400, {'detail': 'invalid sound upload'}
            encoded = part.get_payload(decode=True)
            with wave.open(io.BytesIO(encoded), 'rb') as wav:
                self.upload = {'filename': filename, 'channels': wav.getnchannels(),
                               'sample_width': wav.getsampwidth(), 'rate': wav.getframerate(),
                               'frames': wav.getnframes(), 'pcm': wav.readframes(wav.getnframes())}
            self.files[filename] = encoded
            if self.cancel_after_upload is not None:
                self.cancel_after_upload.set()
            return 200, {'status': 'ok', 'path': '/tmp/reachy_mini_sounds/' + filename}
        if method == 'POST' and path == '/api/media/play_sound':
            data = json.loads(body)
            if set(data) != {'file'} or data['file'] not in self.files:
                return 400, {'detail': 'play only an uploaded file'}
            self.playing = data['file']
            if self.cancel_after_play is not None:
                self.cancel_after_play.set()
            if self.reject_play:
                # Simulate the daemon accepting audio before its acknowledgement
                # fails. The caller must still request stop and delete its file.
                return 503, {'detail': 'playback response unavailable'}
            return 200, {'status': 'ok'}
        if method == 'POST' and path == '/api/media/stop_sound':
            self.playing = None
            self.stop_count += 1
            return 200, {'status': 'ok'}
        prefix = '/api/media/sounds/'
        if method == 'DELETE' and path.startswith(prefix):
            filename = path[len(prefix):]
            if filename not in self.files:
                return 404, {'detail': 'sound not found'}
            del self.files[filename]
            return 200, {'status': 'ok'}
        return 404, {'detail': 'unknown route'}


class DaemonHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _handle(self):
        try:
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            status, result = self.server.fixture.dispatch(self.command, self.path, self.headers, body)
        except Exception as exc:
            status, result = 400, {'fixture_error': type(exc).__name__}
        encoded = json.dumps(result).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    do_GET = do_POST = do_DELETE = _handle


class VirtualClock:
    def __init__(self):
        self.elapsed = 0.

    def now(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds
        if self.elapsed > 5:
            raise AssertionError('short fixture audio must finish promptly')


class WirelessHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), DaemonHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        # Keep the loopback fixture independent of the live demo's chosen speaker.
        preferences = TemporaryDirectory()
        self.addCleanup(preferences.cleanup)
        selection = patch('speech.output.SELECTION_PATH',
                          Path(preferences.name) / 'audio-output.json')
        selection.start()
        self.addCleanup(selection.stop)
        self.fixture = self.server.fixture = DaemonFixture()
        self.env = {'DND_REACHY_MODE': 'wireless', 'DND_REACHY_HOST': '127.0.0.1',
                    'DND_REACHY_PORT': str(self.server.server_port)}
        self.connection = ReachyConnection.from_env(self.env)
        self.clock = VirtualClock()
        self.events = []
        self.samples = np.tile(np.array([-1., -.5, 0., .5, 1.], dtype=np.float32), 480)

    def play(self, cancelled=lambda: False):
        play_wireless(self.samples, 24000, None, cancelled, 'loopback-game', connection=self.connection,
                      emit=lambda event, **data: self.events.append((event, data)),
                      clock=self.clock.now, sleep=self.clock.sleep)

    def assert_only_other_app_file_remains(self):
        self.assertEqual(self.fixture.files, {'other-app.wav': b'do not delete'})

    def test_status_and_volume_use_real_fixed_http_transport_without_sdk_or_usb(self):
        with patch.dict('os.environ', {**self.env, 'http_proxy': 'http://127.0.0.1:1'}), \
                patch('speech.audio.subprocess.run', side_effect=AssertionError('no SDK/mixer process needed')):
            validate_wireless_daemon(self.connection.request('GET', '/api/daemon/status'),
                                     self.connection.request('GET', '/api/media/status'),
                                     self.connection.request('GET', '/api/update/install-source'))
            self.assertEqual(audio.get_state(), {'available': True, 'volume': 47, 'muted': False})
        self.assertEqual(self.fixture.calls, [('GET', '/api/daemon/status'), ('GET', '/api/media/status'),
                                             ('GET', '/api/update/install-source'), ('GET', '/api/volume/current')])
        self.assertIsNone(self.fixture.upload)
        self.assert_only_other_app_file_remains()

    def test_multipart_contains_real_wav_and_play_stop_delete_use_only_our_filename(self):
        self.play()
        upload = self.fixture.upload
        self.assertEqual((upload['channels'], upload['sample_width'], upload['rate'], upload['frames']),
                         (1, 2, 24000, len(self.samples)))
        np.testing.assert_array_equal(np.frombuffer(upload['pcm'], dtype='<i2'),
                                      (self.samples * 32767).astype('<i2'))
        self.assertEqual(self.fixture.calls, [('POST', '/api/media/sounds/upload'),
                                             ('POST', '/api/media/play_sound'), ('POST', '/api/media/stop_sound'),
                                             ('DELETE', '/api/media/sounds/' + upload['filename'])])
        self.assertEqual(self.fixture.stop_count, 1)
        self.assertIsNone(self.fixture.playing)
        self.assert_only_other_app_file_remains()
        self.assertEqual([event for event, _ in self.events], ['audio_start', 'audio_end'])
        self.assertEqual(self.events[0][1]['completion'], 'estimated')
        self.assertFalse(self.events[0][1]['motion'])
        self.assertFalse(self.events[-1][1]['cancelled'])

    def test_cancel_after_upload_deletes_file_without_playing_or_stopping_other_audio(self):
        cancelled = self.fixture.cancel_after_upload = threading.Event()
        self.fixture.playing = 'other-app.wav'
        self.play(cancelled.is_set)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.fixture.calls, [('POST', '/api/media/sounds/upload'),
                                             ('DELETE', '/api/media/sounds/' + self.fixture.upload['filename'])])
        self.assertEqual(self.fixture.playing, 'other-app.wav')
        self.assertEqual(self.fixture.stop_count, 0)
        self.assertEqual(self.events, [])
        self.assert_only_other_app_file_remains()

    def test_cancel_when_playback_is_acknowledged_stops_and_cleans_up(self):
        cancelled = self.fixture.cancel_after_play = threading.Event()
        self.play(cancelled.is_set)
        self.assertEqual(self.clock.elapsed, 0)
        self.assertEqual(self.fixture.stop_count, 1)
        self.assertIsNone(self.fixture.playing)
        self.assertTrue(self.events[-1][1]['cancelled'])
        self.assert_only_other_app_file_remains()

    def test_failed_play_acknowledgement_still_stops_and_deletes_accepted_audio(self):
        self.fixture.reject_play = True
        with self.assertRaisesRegex(RuntimeError, 'HTTP 503'):
            self.play()
        self.assertEqual(self.fixture.stop_count, 1)
        self.assertIsNone(self.fixture.playing)
        self.assertEqual(self.events, [])
        self.assert_only_other_app_file_remains()


if __name__ == '__main__':
    unittest.main()
