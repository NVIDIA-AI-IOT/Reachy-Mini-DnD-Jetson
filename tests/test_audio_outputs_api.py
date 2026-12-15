# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Speaker discovery/selection/volume through the real game HTTP boundary."""
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import Table, make_handler
from speech import audio, output
from tests.test_app import FakeNarrator

REACHY = 'alsa_output.usb-Pollen_Robotics_Reachy_Mini_Audio_100025-00.analog-stereo'
USB = 'alsa_output.usb-Conference_Speaker_9876-00.analog-stereo'
USB_ID = 'usb:' + hashlib.sha256(USB.encode()).hexdigest()


class Mixer:
    def __init__(self):
        self.usb_present = True
        self.volumes = {REACHY: 45, USB: 70}
        self.muted = {REACHY: False, USB: True}
        self.calls = []

    def devices(self):
        return [{'id': USB_ID, 'label': 'Conference speaker', 'sink': USB}] if self.usb_present else []

    def pactl(self, *args):
        self.calls.append(args)
        if args == ('list', 'short', 'sinks'):
            return '1\t' + REACHY + '\tPipeWire\n'
        command, sink, *extra = args
        if sink not in self.volumes:
            raise AssertionError('Unlisted speaker was touched')
        if command == 'get-sink-volume':
            return 'Volume: ' + str(self.volumes[sink]) + '%'
        if command == 'get-sink-mute':
            return 'Mute: ' + ('yes' if self.muted[sink] else 'no')
        if command == 'set-sink-volume':
            self.volumes[sink] = int(extra[0].rstrip('%'))
            return ''
        if command == 'set-sink-mute':
            self.muted[sink] = extra[0] != '0'
            return ''
        raise AssertionError(args)


class AudioOutputsHttpTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'audio-output.json'
        self.mixer = Mixer()
        for context in (patch.object(output, 'SELECTION_PATH', self.path),
                        patch.object(output, '_discover', side_effect=self.mixer.devices),
                        patch.object(audio, '_pactl', side_effect=self.mixer.pactl),
                        patch.dict('os.environ', {'DND_REACHY_MODE': 'usb'})):
            context.start()
            self.addCleanup(context.stop)
        self.table = Table(FakeNarrator())
        self.before = self.table.state()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.table))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.assertEqual(self.table.state(), self.before)

    def call(self, path='/api/audio/outputs', body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.url + path, data=data, headers={'Content-Type': 'application/json', **(headers or {})})
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def test_selection_and_bound_volume_change_only_selected_speaker(self):
        code, state = self.call()
        self.assertEqual((code, state['selected'], state['volume']), (200, 'reachy', 45))
        self.assertNotIn(USB, json.dumps(state))
        self.assertEqual({item['id'] for item in state['outputs']}, {'reachy', USB_ID})
        code, state = self.call(body={'output_id': USB_ID})
        self.assertEqual((code, state['selected'], state['volume'], state['muted']), (200, USB_ID, 70, True))
        code, state = self.call('/api/audio', {'volume': 55, 'output_id': USB_ID})
        self.assertEqual((code, state['volume'], state['muted']), (200, 55, False))
        self.assertEqual(self.mixer.volumes[REACHY], 45)
        self.assertEqual(self.call('/api/audio')[1]['volume'], 55)
        self.assertEqual(output.selection_id(), USB_ID)
        self.assertEqual(self.call(body={'output_id': 'reachy'})[1]['volume'], 45)
        self.assertIsNone(self.table.speech)

    def test_unknown_or_host_supplied_targets_never_replace_selection(self):
        self.call(body={'output_id': USB_ID})
        previous = self.path.read_bytes()
        for body in ({'output_id': USB}, {'output_id': '/dev/snd'}, {'output_id': 'http://host/audio'},
                     {'output_id': True}, {'output_id': None}, {'output_id': 'reachy', 'sink': USB},
                     {'output_id': 'reachy', 'host': '10.0.0.2'}, {}):
            with self.subTest(body=body):
                self.assertEqual(self.call(body=body)[0], 400)
                self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(self.call(body={'output_id': 'usb:' + 'f' * 64})[0], 503)
        self.assertEqual(self.path.read_bytes(), previous)

    def test_unplugged_speaker_keeps_choice_and_never_falls_back(self):
        self.call(body={'output_id': USB_ID})
        self.mixer.usb_present = False
        self.mixer.calls.clear()
        code, state = self.call()
        self.assertEqual((code, state['selected'], state['available']), (200, USB_ID, False))
        self.assertEqual(self.call('/api/audio', {'volume': 80, 'output_id': USB_ID})[0], 503)
        self.assertEqual(self.mixer.calls, [])
        self.assertEqual(output.selection_id(), USB_ID)
        self.assertEqual(self.call(body={'output_id': 'reachy'})[1]['volume'], 45)

    def test_stale_browser_cannot_change_newly_selected_speaker(self):
        self.call(body={'output_id': USB_ID})
        self.mixer.calls.clear()
        code, state = self.call('/api/audio', {'volume': 99, 'output_id': 'reachy'})
        self.assertEqual(code, 409)
        self.assertIn('another window', state['error'])
        self.assertEqual(self.mixer.calls, [])
        self.assertEqual(self.mixer.volumes[USB], 70)

    def test_output_mutations_keep_origin_and_payload_validation(self):
        code, _ = self.call(body={'output_id': USB_ID}, headers={'Origin': 'http://evil.example'})
        self.assertEqual(code, 403)
        self.assertFalse(self.path.exists())
        for body in ({'volume': 50, 'output_id': None}, {'volume': 50, 'output_id': 'bad'},
                     {'volume': 50, 'sink': USB}, {'volume': True, 'output_id': USB_ID}):
            self.assertEqual(self.call('/api/audio', body)[0], 400)
        self.assertFalse(any(c[0].startswith('set-') for c in self.mixer.calls))

    def test_discovery_failure_does_not_disable_working_reachy_volume(self):
        with patch.object(output, '_discover', side_effect=output.OutputError('USB inventory unavailable')):
            code, state = self.call()
        self.assertEqual((code, state['selected'], state['available'], state['volume']), (200, 'reachy', True, 45))
        self.assertIn('discovery_error', state)
        self.assertEqual(state['outputs'], [{'id': 'reachy', 'label': 'Reachy Mini'}])

    def test_device_loss_during_selection_returns_committed_choice_with_unavailable_volume(self):
        discover = self.mixer.devices
        def unplug_after_validation():
            devices = discover()
            self.mixer.usb_present = False
            return devices
        with patch.object(output, '_discover', side_effect=unplug_after_validation):
            code, state = self.call(body={'output_id': USB_ID})
        self.assertEqual((code, state['selected'], state['available']), (200, USB_ID, False))
        self.assertEqual(output.selection_id(), USB_ID)


if __name__ == '__main__':
    unittest.main()
