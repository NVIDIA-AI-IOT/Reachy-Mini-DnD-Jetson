# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import unittest
from unittest.mock import patch

from speech import gain


SINK = 'alsa_output.usb-Pollen_Robotics_Reachy_Mini_Audio_test-00.analog-stereo'


def devices(card='7', vendor='0x38fb', product='0x1001'):
    return json.dumps([
        {'name': 'alsa_output.other', 'properties': {'alsa.card': '1'}},
        {'name': SINK, 'properties': {
            'alsa.card': card, 'device.vendor.id': vendor, 'device.product.id': product}},
    ])


def master(db):
    return ("Simple mixer control 'PCM',1\n"
            '  Capabilities: pvolume pvolume-joined pswitch pswitch-joined\n'
            '  Playback channels: Mono\n'
            '  Limits: Playback 0 - 60\n'
            f'  Mono: Playback 40 [67%] [{db:.2f}dB] [on]\n')


class SpeechAudioTests(unittest.TestCase):
    def test_removes_hidden_master_attenuation_on_current_card(self):
        with patch('speech.gain._run', side_effect=[devices(), master(-20), '', master(0)]) as run:
            result = gain.ensure_speaker_gain(SINK)
        self.assertEqual(result, {'card': 7, 'master_before_db': -20.0,
                                  'master_db': 0.0, 'changed': True})
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ['pactl', '--format=json', 'list', 'sinks'],
            ['amixer', '-c', '7', 'sget', 'PCM,1'],
            ['amixer', '-c', '7', 'sset', 'PCM,1', '0dB'],
            ['amixer', '-c', '7', 'sget', 'PCM,1'],
        ])

    def test_already_unity_only_reads_device(self):
        with patch('speech.gain._run', side_effect=[devices(), master(0)]) as run:
            self.assertFalse(gain.ensure_speaker_gain(SINK)['changed'])
        self.assertEqual(run.call_count, 2)

    def test_other_or_missing_device_is_never_modified(self):
        for description in (devices(vendor='0x1234'), devices(product='0x9999'), '[]', devices(card='')):
            with self.subTest(description=description):
                with patch('speech.gain._run', return_value=description) as run:
                    with self.assertRaises(RuntimeError):
                        gain.ensure_speaker_gain(SINK)
                self.assertEqual(run.call_count, 1)

    def test_missing_separate_master_is_never_modified(self):
        with patch('speech.gain._run', side_effect=[devices(), "Simple mixer control 'PCM',0\n"]) as run:
            with self.assertRaises(RuntimeError):
                gain.ensure_speaker_gain(SINK)
        self.assertEqual(run.call_count, 2)

    def test_failed_readback_is_reported(self):
        with patch('speech.gain._run', side_effect=[devices(), master(-20), '', master(-20)]):
            with self.assertRaisesRegex(RuntimeError, 'did not reach 0 dB'):
                gain.ensure_speaker_gain(SINK)


if __name__ == '__main__':
    unittest.main()
