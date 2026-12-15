# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import subprocess
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from speech import audio
from app import Table, make_handler
from tests.test_app import FakeNarrator


REACHY = 'alsa_output.usb-Pollen_Robotics_Reachy_Mini_Audio_100025-00.analog-stereo'
OTHER = 'alsa_output.platform-hda.stereo-fallback'


class Pactl:
    """A fake mixer with a different default speaker and independently muted Reachy."""
    def __init__(self, volume=62, muted=False, connected=True):
        self.volume = volume
        self.muted = muted
        self.connected = connected
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        args = command[1:]
        if args == ['list', 'short', 'sinks']:
            output = '40\t' + OTHER + '\tPipeWire\tRUNNING\n'
            if self.connected:
                output += '41\t' + REACHY + '\tPipeWire\tIDLE\n'
        else:
            if args[1] != REACHY:
                raise AssertionError('Attempted to control a different speaker')
            if args[0] == 'get-sink-volume':
                output = f'Volume: front-left: 40632 / {self.volume}% / -12.47 dB, front-right: 40632 / {self.volume}% / -12.47 dB\n        balance 0.00\n'
            elif args[0] == 'get-sink-mute':
                output = 'Mute: ' + ('yes' if self.muted else 'no') + '\n'
            elif args[0] == 'set-sink-volume':
                self.volume = int(args[2][:-1])
                output = ''
            elif args[0] == 'set-sink-mute':
                self.muted = args[2] != '0'
                output = ''
            else:
                raise AssertionError(command)
        return subprocess.CompletedProcess(command, 0, output, '')


class _IsolatedUsbAudioTests(unittest.TestCase):
    def setUp(self):
        # These fixtures emulate the Lite speaker, independent of live demo settings.
        preferences = TemporaryDirectory()
        self.addCleanup(preferences.cleanup)
        selection = patch('speech.output.SELECTION_PATH',
                          Path(preferences.name) / 'audio-output.json')
        selection.start()
        self.addCleanup(selection.stop)
        environment = patch.dict('os.environ', {'DND_REACHY_MODE': 'usb'})
        environment.start()
        self.addCleanup(environment.stop)


class AudioTests(_IsolatedUsbAudioTests):
    def test_read_actual_reachy_volume_and_mute_without_touching_default(self):
        mixer = Pactl(volume=62, muted=True)
        with patch('speech.audio.subprocess.run', side_effect=mixer):
            self.assertEqual(audio.get_state(), {'available': True, 'volume': 62, 'muted': True})
        self.assertEqual([command[1] for command, _ in mixer.calls], ['list', 'get-sink-volume', 'get-sink-mute'])
        for _, options in mixer.calls:
            self.assertEqual(options['timeout'], 2)
            self.assertEqual(options['env']['LC_ALL'], 'C')
            self.assertTrue(options['check'])
            self.assertNotIn('shell', options)

    def test_positive_volume_unmutes_and_returns_readback(self):
        mixer = Pactl(volume=62, muted=True)
        with patch('speech.audio.subprocess.run', side_effect=mixer):
            self.assertEqual(audio.set_volume(85), {'available': True, 'volume': 85, 'muted': False})
        self.assertIn((['pactl', 'set-sink-volume', REACHY, '85%']), [command for command, _ in mixer.calls])
        self.assertEqual([command[1] for command, _ in mixer.calls],
                         ['list', 'set-sink-volume', 'set-sink-mute', 'get-sink-volume', 'get-sink-mute'])

    def test_zero_silences_without_unmuting(self):
        mixer = Pactl(muted=True)
        with patch('speech.audio.subprocess.run', side_effect=mixer):
            self.assertEqual(audio.set_volume(0), {'available': True, 'volume': 0, 'muted': True})
        self.assertFalse(any(command[1] == 'set-sink-mute' for command, _ in mixer.calls))

    def test_invalid_values_never_run_a_command(self):
        with patch('speech.audio.subprocess.run') as run:
            for value in (True, False, None, -1, 101, 3.5, '80', [], {}):
                with self.subTest(value=value), self.assertRaises(audio.AudioError) as error:
                    audio.set_volume(value)
                self.assertEqual(error.exception.status, 400)
            run.assert_not_called()

    def test_disconnected_reachy_never_falls_back_to_another_speaker(self):
        mixer = Pactl(connected=False)
        with patch('speech.audio.subprocess.run', side_effect=mixer):
            with self.assertRaises(audio.AudioError) as error:
                audio.set_volume(80)
        self.assertEqual(error.exception.status, 503)
        self.assertEqual([command for command, _ in mixer.calls], [['pactl', 'list', 'short', 'sinks']])

    def test_command_failures_are_reported_without_raw_system_details(self):
        for failure in (FileNotFoundError('not installed'), subprocess.TimeoutExpired('pactl', 2),
                        subprocess.CalledProcessError(1, 'pactl', stderr='private details')):
            with self.subTest(failure=type(failure)), patch('speech.audio.subprocess.run', side_effect=failure):
                with self.assertRaises(audio.AudioError) as error:
                    audio.get_state()
                self.assertEqual(error.exception.status, 503)
                self.assertNotIn('private', str(error.exception))

    def test_unrecognized_mixer_output_is_unavailable(self):
        with patch('speech.audio._pactl', side_effect=['no volume', 'Mute: no']):
            with self.assertRaises(audio.AudioError):
                audio._state(REACHY)


class AudioHttpTests(_IsolatedUsbAudioTests):
    @classmethod
    def setUpClass(cls):
        cls.table = Table(FakeNarrator())
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(cls.table))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = 'http://127.0.0.1:' + str(cls.server.server_port) + '/api/audio'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, body=None, **headers):
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.url, data=data, headers={'Content-Type': 'application/json', **headers})
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def test_read_and_change_volume_leave_the_adventure_untouched(self):
        before = self.table.state()
        mixer = Pactl(volume=62, muted=True)
        with patch('speech.audio.subprocess.run', side_effect=mixer):
            self.assertEqual(self.request(), (200, {'available': True, 'volume': 62, 'muted': True}))
            self.assertEqual(self.request({'volume': 100}), (200, {'available': True, 'volume': 100, 'muted': False}))
        self.assertEqual(self.table.state(), before)
        self.assertIsNone(self.table.speech)

    def test_unavailable_get_is_graceful_and_post_returns_503(self):
        before = self.table.state()
        with patch('speech.audio.subprocess.run', side_effect=Pactl(connected=False)):
            code, state = self.request()
            self.assertEqual(code, 200)
            self.assertEqual((state['available'], state['volume']), (False, None))
            self.assertIn('USB speaker', state['error'])
            self.assertEqual(self.request({'volume': 80})[0], 503)
        self.assertEqual(self.table.state(), before)

    def test_invalid_and_cross_origin_posts_do_not_change_audio_or_game(self):
        before = self.table.state()
        with patch('speech.audio.subprocess.run') as run:
            for body in ({}, {'volume': True}, {'volume': '80'}, {'volume': 101}, [], {'volume': 'x' * 5000}):
                with self.subTest(body=repr(body)[:80]):
                    self.assertEqual(self.request(body)[0], 400)
            self.assertEqual(self.request({'volume': 80}, Origin='http://unrelated.example')[0], 403)
            self.assertEqual(self.request({'volume': 80}, **{'Content-Type': 'text/plain'})[0], 415)
            run.assert_not_called()
        self.assertEqual(self.table.state(), before)


if __name__ == '__main__':
    unittest.main()
