# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import contextlib
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from speech import wireless_control


HEAD = [[1., 0., 0., 0.], [0., 1., 0., 0.], [0., 0., 1., 0.], [0., 0., 0., 1.]]


def command(kind):
    return lambda **kwargs: SimpleNamespace(kind=kind, **kwargs)


class WirelessControlTests(unittest.TestCase):
    def setUp(self):
        self.connection = Mock(mode='wireless', host='192.168.20.12', port=8000)
        self.client = Mock()
        self.client.get_status.return_value = SimpleNamespace(wireless_version=True, version='1.11.0')
        self.client.send_task_request.return_value = 'task-1'
        self.sdk = SimpleNamespace(
            version='1.11.0',
            WSClient=Mock(return_value=self.client),
            GotoTaskRequest=command('goto'), SetFullTargetCmd=command('target'),
            SetAutomaticBodyYawCmd=command('automatic_yaw'),
            SetTorqueCmd=command('torque'), SetVolumeCmd=command('volume'),
            min_jerk='minjerk',
        )
        patcher = patch.object(wireless_control, '_load_sdk', return_value=self.sdk)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_connection_uses_only_explicit_control_endpoint(self):
        robot = wireless_control.WirelessRobot(self.connection)
        self.sdk.WSClient.assert_called_once_with(host='192.168.20.12', port=8000)
        self.client.wait_for_connection.assert_called_once_with(timeout=5.)
        self.client.send_command.assert_not_called()
        self.connection.request.assert_not_called()
        robot.close()
        robot.close()
        self.client.disconnect.assert_called_once()

    def test_does_not_accept_lite_or_unconfirmed_robot(self):
        for value in (False, None, 'true', 1):
            with self.subTest(value=value):
                self.client.reset_mock()
                self.client.get_status.return_value = SimpleNamespace(wireless_version=value)
                with self.assertRaisesRegex(RuntimeError, 'not a Reachy Mini Wireless'):
                    wireless_control.WirelessRobot(self.connection)
                self.client.disconnect.assert_called_once()
                self.client.send_command.assert_not_called()

    def test_connection_failure_closes_client(self):
        self.client.wait_for_connection.side_effect = TimeoutError('offline')
        with self.assertRaises(TimeoutError):
            wireless_control.WirelessRobot(self.connection)
        self.client.disconnect.assert_called_once()
        self.client.send_command.assert_not_called()

    def test_usb_mode_is_rejected_before_sdk_connection(self):
        self.connection.mode = 'usb'
        with self.assertRaises(ValueError):
            wireless_control.WirelessRobot(self.connection)
        self.sdk.WSClient.assert_not_called()

    def test_ipv6_literal_is_bracketed_for_sdk_websocket_url(self):
        self.connection.host = 'fd00::12'
        wireless_control.WirelessRobot(self.connection).close()
        self.sdk.WSClient.assert_called_once_with(host='[fd00::12]', port=8000)

    def test_motion_matches_worker_contract_without_audio_or_body_yaw(self):
        robot = wireless_control.WirelessRobot(self.connection)
        robot.enable_motors()
        robot.set_target(head=HEAD, antennas=[-.1, .1])
        commands = [call.args[0] for call in self.client.send_command.call_args_list]
        self.assertEqual([item.kind for item in commands], ['automatic_yaw', 'torque', 'target'])
        self.assertFalse(commands[0].enabled)
        self.assertTrue(commands[1].on)
        self.assertEqual(commands[2].head, sum(HEAD, []))
        self.assertIsNone(commands[2].body_yaw)
        self.connection.request.assert_not_called()

    def test_goto_waits_for_confirmed_sdk_completion(self):
        robot = wireless_control.WirelessRobot(self.connection)
        robot.goto_target(head=HEAD, antennas=[-.1, .1], duration=.4)
        request = self.client.send_task_request.call_args.args[0]
        self.assertEqual(request.head, sum(HEAD, []))
        self.assertEqual(request.method, 'minjerk')
        self.assertIsNone(request.body_yaw)
        self.client.wait_for_task_completion.assert_called_once_with('task-1', timeout=1.4)

    def test_invalid_motion_never_reaches_robot(self):
        robot = wireless_control.WirelessRobot(self.connection)
        for kwargs in ({}, {'head': [0] * 16}, {'antennas': [0]},
                       {'antennas': [0, float('nan')]}, {'body_yaw': float('inf')},
                       {'body_yaw': True}, {'head': [[float('nan')] * 4] * 4}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                robot.set_target(**kwargs)
        for duration in (0, -1, float('nan'), True):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                robot.goto_target(head=HEAD, duration=duration)
        self.client.send_command.assert_not_called()
        self.client.send_task_request.assert_not_called()

    def test_volume_only_sends_volume_and_verifies_without_test_beep(self):
        self.connection.request.side_effect = [{'volume': 20}, {'volume': 65}]
        with patch.object(wireless_control.time, 'sleep'):
            self.assertEqual(wireless_control.set_volume(self.connection, 65), 65)
        sent = self.client.send_command.call_args.args[0]
        self.assertEqual(vars(sent), {'kind': 'volume', 'volume': 65})
        self.client.send_command.assert_called_once()
        self.client.send_task_request.assert_not_called()
        self.client.disconnect.assert_called_once()
        for call in self.connection.request.call_args_list:
            self.assertEqual(call.args, ('GET', '/api/volume/current'))

    def test_invalid_volume_or_failed_readback_is_reported(self):
        for volume in (-1, 101, True, 50.5, '50'):
            with self.subTest(volume=volume), self.assertRaises(ValueError):
                wireless_control.set_volume(self.connection, volume)
        self.sdk.WSClient.assert_not_called()
        self.connection.request.return_value = {'volume': True}
        with self.assertRaisesRegex(RuntimeError, 'invalid volume'):
            wireless_control.set_volume(self.connection, 50)
        self.client.disconnect.assert_called_once()

    def test_unconfirmed_volume_times_out_and_disconnects(self):
        self.connection.request.return_value = {'volume': 20}
        with patch.object(wireless_control.time, 'monotonic', side_effect=[10, 10, 11, 13]), \
                patch.object(wireless_control.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'did not confirm'):
                wireless_control.set_volume(self.connection, 65)
        self.client.disconnect.assert_called_once()

    def test_closed_adapter_cannot_send_motion(self):
        robot = wireless_control.WirelessRobot(self.connection)
        robot.close()
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            robot.set_target(head=HEAD)
        self.client.send_command.assert_not_called()

    def test_cli_returns_only_confirmed_volume(self):
        with patch('speech.connection.ReachyConnection.from_env', return_value=self.connection), \
                patch.object(wireless_control, 'set_volume', return_value=42), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(wireless_control.main(['--volume', '42']), 0)
        self.assertEqual(output.getvalue(), '{"volume": 42}\n')

    def test_cli_does_not_expose_remote_error_text(self):
        with patch('speech.connection.ReachyConnection.from_env', return_value=self.connection), \
                patch.object(wireless_control, 'set_volume', side_effect=RuntimeError('private error details')), \
                contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(wireless_control.main(['--volume', '42']), 1)
        self.assertNotIn('private error details', output.getvalue())


    def test_matching_19_sdk_and_daemon_are_accepted_without_media_requests(self):
        self.sdk.version = '1.9.0'
        self.client.get_status.return_value = SimpleNamespace(wireless_version=True, version='1.9.0')
        wireless_control.WirelessRobot(self.connection).close()
        self.client.send_command.assert_not_called()
        self.connection.request.assert_not_called()

    def test_mismatched_or_unknown_daemon_is_closed_before_any_command(self):
        for version in ('1.9.0', '1.3.1', '1.12.0', ''):
            with self.subTest(version=version):
                self.client.reset_mock()
                self.client.get_status.return_value = SimpleNamespace(wireless_version=True, version=version)
                with self.assertRaises(RuntimeError):
                    wireless_control.WirelessRobot(self.connection)
                self.client.disconnect.assert_called_once()
                self.client.send_command.assert_not_called()

    def test_missing_ws_version_uses_only_read_only_install_metadata(self):
        self.client.get_status.return_value = SimpleNamespace(wireless_version=True, version=None)
        self.connection.request.return_value = {'version': '1.11.0'}
        wireless_control.WirelessRobot(self.connection).close()
        self.connection.request.assert_called_once_with('GET', '/api/update/install-source')
        self.client.send_command.assert_not_called()


class WirelessSDKVersionTests(unittest.TestCase):
    def test_preflight_imports_control_dependencies_before_reporting_ready(self):
        with patch.object(wireless_control, '_load_sdk', return_value=SimpleNamespace(version='1.11.0')) as load:
            self.assertEqual(wireless_control.check_sdk(), '1.11.0')
        load.assert_called_once_with()
        with patch.object(wireless_control, '_load_sdk', side_effect=ImportError('gi missing')):
            with self.assertRaisesRegex(ImportError, 'gi missing'):
                wireless_control.check_sdk()

    def test_supported_sdk_versions_are_accepted(self):
        for version in ('1.9.0', '1.11.0'):
            with self.subTest(version=version), patch.object(wireless_control.metadata, 'version', return_value=version):
                self.assertEqual(wireless_control._check_sdk_version(), version)

    def test_lite_sdk_is_not_reused_for_wireless(self):
        with patch.object(wireless_control.metadata, 'version', return_value='1.3.1'):
            with self.assertRaisesRegex(RuntimeError, 'requires reachy-mini==1.9.0 or 1.11.0'):
                wireless_control._load_sdk()

    def test_missing_sdk_has_actionable_message(self):
        with patch.object(wireless_control.metadata, 'version',
                          side_effect=wireless_control.metadata.PackageNotFoundError):
            with self.assertRaisesRegex(RuntimeError, 'DND_SPEECH_PYTHON'):
                wireless_control._load_sdk()


if __name__ == '__main__':
    unittest.main()
