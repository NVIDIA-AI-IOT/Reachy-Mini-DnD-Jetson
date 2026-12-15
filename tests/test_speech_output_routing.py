# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Output selection applies per reply, independently of robot motion; no audio."""
from contextlib import ExitStack
import io
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from speech.connection import ReachyConnection
from speech.output import OutputError
from speech.scripts import worker


USB_SINK = 'alsa_output.usb-Demo_Speaker-00.analog-stereo'
USB_OUTPUT = {'id': 'usb:' + 'a' * 64, 'kind': 'usb', 'sink': USB_SINK}
REACHY_OUTPUT = {'id': 'reachy', 'kind': 'reachy'}


class OutputRoutingTests(unittest.TestCase):
    def setUp(self):
        self.samples = np.zeros(2400)
        self.robot = MagicMock()
        self.motion = MagicMock()
        self.motion.active_name = 'welcoming1'
        self.motion.evaluate.return_value = ('head pose', [-.1, .1])

    def test_selected_external_usb_routes_once_for_both_robot_connections(self):
        for mode in ('usb', 'wireless'):
            with self.subTest(mode=mode), \
                    patch.object(worker, 'selected_output', return_value=USB_OUTPUT) as selected, \
                    patch.object(worker, 'play') as play, \
                    patch('speech.wireless.play_wireless') as remote:
                worker.play_reply(self.samples, 24000, self.robot, lambda: False, 'game', self.motion,
                                  connection=SimpleNamespace(mode=mode))
            selected.assert_called_once_with()
            play.assert_called_once_with(self.samples, 24000, self.robot, unittest.mock.ANY, 'game',
                                         self.motion, sink=USB_SINK, gainenabled=False)
            remote.assert_not_called()

    def test_selection_change_during_reply_waits_for_next_reply(self):
        selection = dict(USB_OUTPUT)
        outputs = []
        def playing(*args, **kwargs):
            outputs.append(('usb', kwargs['sink']))
            selection.clear()
            selection.update(REACHY_OUTPUT)
        with patch.object(worker, 'selected_output', side_effect=lambda: dict(selection)) as read, \
                patch.object(worker, 'play', side_effect=playing) as usb, \
                patch('speech.wireless.play_wireless', side_effect=lambda *a, **kw: outputs.append(('reachy', None))) as remote:
            connection = SimpleNamespace(mode='wireless')
            worker.play_reply(self.samples, 24000, self.robot, lambda: False, 'first', self.motion,
                              connection=connection)
            remote.assert_not_called()
            worker.play_reply(self.samples, 24000, self.robot, lambda: False, 'second', self.motion,
                              connection=connection)
        self.assertEqual(outputs, [('usb', USB_SINK), ('reachy', None)])
        self.assertEqual(read.call_count, 2)
        usb.assert_called_once()
        remote.assert_called_once()

    def test_reachy_selection_keeps_wireless_and_lite_paths(self):
        for mode in ('usb', 'wireless'):
            with self.subTest(mode=mode), \
                    patch.object(worker, 'selected_output', return_value=REACHY_OUTPUT), \
                    patch.object(worker, 'play') as local, \
                    patch('speech.wireless.play_wireless') as remote:
                worker.play_reply(self.samples, 24000, None, lambda: False, 'game',
                                  connection=SimpleNamespace(mode=mode))
                expected, unused = (remote, local) if mode == 'wireless' else (local, remote)
                expected.assert_called_once()
                unused.assert_not_called()
                self.assertNotIn('sink', expected.call_args.kwargs)

    def test_unavailable_usb_never_falls_back_or_moves_robot(self):
        with patch.object(worker, 'selected_output', side_effect=OutputError('Selected USB speaker disconnected.')), \
                patch.object(worker, 'play') as local, patch('speech.wireless.play_wireless') as remote:
            with self.assertRaises(OutputError):
                worker.play_reply(self.samples, 24000, self.robot, lambda: False, 'game', self.motion,
                                  connection=SimpleNamespace(mode='wireless'))
        local.assert_not_called()
        remote.assert_not_called()
        self.robot.set_target.assert_not_called()

    def test_cancelled_reply_does_not_resolve_or_start_output(self):
        with patch.object(worker, 'selected_output') as read, patch.object(worker, 'play') as local:
            worker.play_reply(self.samples, 24000, None, lambda: True, 'game',
                              connection=SimpleNamespace(mode='usb'))
        read.assert_not_called()
        local.assert_not_called()

    def test_external_paplay_preserves_wireless_motion_without_reachy_gain_or_upload(self):
        process = MagicMock()
        process.returncode = None
        process.poll.side_effect = lambda: process.returncode
        process.stderr = io.BytesIO()
        def finished(seconds):
            process.returncode = 0
        sdk = SimpleNamespace(create_head_pose=lambda: 'neutral pose')
        with patch.dict('sys.modules', {'reachy_mini.utils': sdk}), \
                patch.object(worker, 'selected_output', return_value=USB_OUTPUT), \
                patch.object(worker, 'speaker_sink') as default_sink, \
                patch.object(worker, 'ensure_speaker_gain') as gain, \
                patch.object(worker.subprocess, 'Popen', return_value=process) as popen, \
                patch.object(worker.time, 'sleep', side_effect=finished), \
                patch.object(worker, 'event'), \
                patch('speech.wireless.play_wireless') as remote:
            worker.play_reply(self.samples, 24000, self.robot, lambda: False, 'game', self.motion,
                              connection=SimpleNamespace(mode='wireless'))
        self.assertEqual(popen.call_args.args[0][:3], ['paplay', '--device=' + USB_SINK, '--volume=65536'])
        self.assertNotIn('shell', popen.call_args.kwargs)
        self.assertIn('--property=node.dont-reconnect=true', popen.call_args.args[0])
        self.assertIn('--property=node.dont-fallback=true', popen.call_args.args[0])
        default_sink.assert_not_called()
        gain.assert_not_called()
        remote.assert_not_called()
        self.robot.set_target.assert_called_once_with(head='head pose', antennas=[-.1, .1])
        self.robot.goto_target.assert_called_once()
        self.assertTrue(process.stderr.closed)

    def test_audio_only_external_output_never_imports_robot_helpers(self):
        process = MagicMock(returncode=0, stderr=io.BytesIO())
        process.poll.return_value = 0
        with patch.dict('sys.modules', {'reachy_mini.utils': None}), \
                patch.object(worker.subprocess, 'Popen', return_value=process) as popen, \
                patch.object(worker, 'ensure_speaker_gain') as gain, patch.object(worker, 'event'):
            worker.play(self.samples, 24000, None, lambda: False, 'game', sink=USB_SINK, gainenabled=False)
        popen.assert_called_once()
        gain.assert_not_called()

    def test_empty_explicit_sink_does_not_fall_back_to_reachy(self):
        with patch.object(worker, 'speaker_sink') as default_sink, \
                patch.object(worker.subprocess, 'Popen') as popen, self.assertRaises(OutputError):
            worker.play(self.samples, 24000, None, lambda: False, 'game', sink='', gainenabled=False)
        default_sink.assert_not_called()
        popen.assert_not_called()


class OutputStartupTests(unittest.TestCase):
    def run_external_startup(self, unavailable=False):
        commands = worker.Commands()
        commands.accept({'cmd': 'cancel', 'session_id': 'game'})
        commands.accept({'cmd': 'say', 'session_id': 'game', 'text': 'Welcome.'})
        def resolve_output():
            if unavailable:
                commands.stopping = True
                raise OutputError('Selected USB speaker disconnected.')
            return USB_OUTPUT
        statuses = [
            {'robot_name': 'reachy_mini', 'state': 'running', 'wireless_version': True,
             'simulation_enabled': False, 'mockup_sim_enabled': False, 'backend_status': {},
             'no_media': True, 'media_released': True},
            {'version': '1.11.0', 'source': 'pypi'},
        ]
        with ExitStack() as stack:
            stack.enter_context(patch.dict('os.environ', {'DND_REACHY_MODE': 'wireless', 'DND_REACHY_HOST': 'robot.local'}))
            stack.enter_context(patch('sys.argv', ['worker', '--no-motion']))
            stack.enter_context(patch.object(worker, 'Commands', return_value=commands))
            stack.enter_context(patch.object(worker.threading, 'Thread'))
            stack.enter_context(patch.object(worker.signal, 'signal'))
            events = stack.enter_context(patch.object(worker, 'event'))
            stack.enter_context(patch.object(worker, 'selection_id', return_value=USB_OUTPUT['id']))
            stack.enter_context(patch.object(worker, 'selected_output', side_effect=resolve_output))
            tts = stack.enter_context(patch.object(worker, 'load_tts', return_value=(SimpleNamespace(voices=['bm_george']), 'CPUExecutionProvider')))
            stack.enter_context(patch.object(worker, 'synthesize', return_value=(np.zeros(2400), 24000)))
            connect = stack.enter_context(patch.object(worker, 'connect_robot'))
            play = stack.enter_context(patch.object(worker, 'play', side_effect=lambda *a, **kw: setattr(commands, 'stopping', True)))
            stack.enter_context(patch('speech.wireless_control.check_sdk', return_value='1.11.0'))
            request = stack.enter_context(patch.object(ReachyConnection, 'request', side_effect=statuses))
            remote = stack.enter_context(patch('speech.wireless.play_wireless'))
            worker.main()
        tts.assert_called_once()
        if unavailable:
            play.assert_not_called()
            events.assert_any_call('speech_error', session_id='game',
                                   error='Selected USB speaker disconnected.')
        else:
            play.assert_called_once()
        connect.assert_not_called()
        remote.assert_not_called()
        self.assertEqual([call.args for call in request.call_args_list],
                         [('GET', '/api/daemon/status'), ('GET', '/api/update/install-source')])

    def test_wireless_external_speaker_needs_identity_but_not_remote_media(self):
        self.run_external_startup()

    def test_unplugged_external_speaker_does_not_prevent_model_loading_or_fall_back(self):
        self.run_external_startup(unavailable=True)

    def test_sample_mode_does_not_read_audio_selection_or_contact_robot(self):
        with tempfile.TemporaryDirectory() as directory:
            sample = str(Path(directory) / 'sample.wav')
            with patch('sys.argv', ['worker', '--sample', sample]), \
                    patch.object(worker.signal, 'signal'), patch.object(worker, 'event'), \
                    patch.object(worker, 'selection_id') as stored, patch.object(worker, 'selected_output') as selected, \
                    patch.object(worker, 'connect_robot') as connect, \
                    patch.object(worker, 'load_tts', return_value=(SimpleNamespace(voices=['bm_george']), 'CPUExecutionProvider')), \
                    patch.object(worker, 'synthesize', return_value=(np.zeros(2400), 24000)):
                worker.main()
            self.assertTrue(Path(sample).is_file())
        stored.assert_not_called()
        selected.assert_not_called()
        connect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
