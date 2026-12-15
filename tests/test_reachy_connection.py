# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Connection configuration and fixed daemon requests without robot/network access."""
import http.client
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from speech.connection import (ReachyConnection, ReachyConfigError,
                               ReachyConnectionError, validate_wireless_daemon,
                               read_wireless_install_source, wireless_daemon_version)


class ReachyConnectionTests(unittest.TestCase):
    def test_default_usb_cannot_be_redirected_by_wireless_settings(self):
        for env in ({}, {'DND_REACHY_HOST': 'http://invalid/path', 'DND_REACHY_PORT': 'invalid'},
                    {'DND_REACHY_MODE': 'usb', 'DND_REACHY_HOST': 'other-robot.local', 'DND_REACHY_PORT': '9000'}):
            with self.subTest(env=env):
                target = ReachyConnection.from_env(env)
                self.assertEqual((target.mode, target.host, target.port, target.base_url),
                                 ('usb', '127.0.0.1', 8000, 'http://127.0.0.1:8000'))

    def test_wireless_has_one_explicit_default_target_and_supports_ip_addresses(self):
        target = ReachyConnection.from_env({'DND_REACHY_MODE': 'wireless'})
        self.assertEqual(target.base_url, 'http://reachy-mini.local:8000')
        for host, expected in (('Reachy-Office.local', 'reachy-office.local'),
                               ('10.0.0.15', '10.0.0.15'), ('::1', '[::1]'), ('[2001:db8::5]', '[2001:db8::5]')):
            with self.subTest(host=host):
                target = ReachyConnection.from_env({'DND_REACHY_MODE': 'wireless',
                                                    'DND_REACHY_HOST': host, 'DND_REACHY_PORT': '9000'})
                self.assertEqual(target.base_url, f'http://{expected}:9000')

    def test_invalid_connection_settings_fail_before_any_network_request(self):
        invalid = [{'DND_REACHY_MODE': value} for value in ('', 'auto', 'USB', 'bluetooth')]
        invalid += [{'DND_REACHY_MODE': 'wireless', 'DND_REACHY_HOST': value} for value in
                    ('', ' http://robot', 'http://robot', 'robot:8000', 'user@robot', 'robot/path',
                     'robot?target=other', 'robot#fragment', 'robot\r\nHost: other', 'robot.local ',
                     '256.1.1.1', 'a..local', '-robot.local', 'a' * 64 + '.local', 'fe80::1%eth0')]
        invalid += [{'DND_REACHY_MODE': 'wireless', 'DND_REACHY_PORT': value} for value in
                    ('', '0', '-1', '65536', '8000.0', ' 8000', '9000/path')]
        with patch('speech.connection.http.client.HTTPConnection') as connect:
            for env in invalid:
                with self.subTest(env=env), self.assertRaises(ReachyConfigError):
                    ReachyConnection.from_env(env)
        connect.assert_not_called()

    def request_fixture(self, body=b'{"available":true}', status=200):
        transport = MagicMock()
        response = transport.getresponse.return_value
        response.status = status
        response.read.return_value = body
        return transport

    def test_requests_use_fixed_target_and_do_not_use_environment_proxies(self):
        target = ReachyConnection.from_env({'DND_REACHY_MODE': 'wireless', 'DND_REACHY_HOST': 'robot.local'})
        transport = self.request_fixture()
        with patch.dict(os.environ, {'http_proxy': 'http://untrusted.example:9999'}), \
                patch('speech.connection.http.client.HTTPConnection', return_value=transport) as connect:
            result = target.request('GET', '/api/media/status', timeout=2, max_bytes=100)
        self.assertEqual(result, {'available': True})
        connect.assert_called_once_with('robot.local', 8000, timeout=2)
        transport.request.assert_called_once_with('GET', '/api/media/status', body=None,
                                                   headers={'Accept': 'application/json'})
        transport.getresponse.return_value.read.assert_called_once_with(101)
        transport.close.assert_called_once()

    def test_json_and_multipart_uploads_keep_the_configured_target(self):
        target = ReachyConnection.from_env({'DND_REACHY_MODE': 'wireless'})
        for kwargs, body, content_type in (
                ({'json_body': {'volume': 35}}, b'{"volume": 35}', 'application/json'),
                ({'data': b'WAV fixture', 'headers': {'Content-Type': 'multipart/form-data; boundary=test'}},
                 b'WAV fixture', 'multipart/form-data; boundary=test')):
            with self.subTest(kwargs=kwargs):
                transport = self.request_fixture(b'')
                with patch('speech.connection.http.client.HTTPConnection', return_value=transport):
                    self.assertEqual(target.request('POST', '/api/media/audio/upload', **kwargs), {})
                self.assertEqual(transport.request.call_args.kwargs['body'], body)
                self.assertEqual(transport.request.call_args.kwargs['headers']['Content-Type'], content_type)

    def test_redirect_errors_and_invalid_responses_are_not_followed(self):
        target = ReachyConnection.from_env({'DND_REACHY_MODE': 'wireless'})
        for status, body, expected in ((302, b'', 'HTTP 302'), (503, b'private details', 'HTTP 503'),
                                       (200, b'not json', 'invalid JSON'), (200, b'x' * 11, 'size limit')):
            with self.subTest(status=status, body=body):
                transport = self.request_fixture(body, status)
                with patch('speech.connection.http.client.HTTPConnection', return_value=transport) as connect, \
                        self.assertRaises(ReachyConnectionError) as caught:
                    target.request('GET', '/api/media/status', max_bytes=10)
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn('private details', str(caught.exception))
                self.assertEqual(connect.call_count, 1)
                transport.close.assert_called_once()

    def test_arbitrary_urls_and_routing_headers_are_rejected_before_connection(self):
        target = ReachyConnection.from_env({'DND_REACHY_MODE': 'wireless'})
        for path in ('http://other/api/status', '//other/api/status', '/api/../private', '/api/status?host=other',
                     '/api/status#fragment', '/api/status\r\nHost: other', '/api//status', '/private'):
            with self.subTest(path=path), patch('speech.connection.http.client.HTTPConnection') as connect, \
                    self.assertRaises(ReachyConnectionError):
                target.request('GET', path)
            connect.assert_not_called()
        for header in ('Host', 'hOsT', 'Content-Length', 'Transfer-Encoding', 'Connection'):
            with self.subTest(header=header), patch('speech.connection.http.client.HTTPConnection') as connect, \
                    self.assertRaises(ReachyConnectionError):
                target.request('GET', '/api/media/status', headers={header: 'other'})
            connect.assert_not_called()

    def test_network_failure_is_bounded_and_connection_closes(self):
        target = ReachyConnection.from_env({'DND_REACHY_MODE': 'wireless'})
        for failure in (TimeoutError('private address'), OSError('private address'), http.client.BadStatusLine('secret')):
            with self.subTest(failure=type(failure).__name__):
                transport = self.request_fixture()
                transport.request.side_effect = failure
                with patch('speech.connection.http.client.HTTPConnection', return_value=transport), \
                        self.assertRaises(ReachyConnectionError) as caught:
                    target.request('GET', '/api/daemon/status')
                self.assertIn('unavailable', str(caught.exception))
                self.assertNotIn('private address', str(caught.exception))
                transport.close.assert_called_once()


class WirelessReadinessTests(unittest.TestCase):
    def setUp(self):
        self.status = {'robot_name': 'reachy_mini', 'state': 'running', 'wireless_version': True,
                       'simulation_enabled': False, 'mockup_sim_enabled': False,
                       'no_media': False, 'media_released': False, 'backend_status': {'error': None}}
        self.media = {'available': True, 'released': False, 'no_media': False}
        self.installed = {'version': '1.11.0', 'source': 'pypi'}

    def test_real_wireless_audio_ready_uses_separate_installed_version_metadata(self):
        self.assertIsNone(validate_wireless_daemon(self.status, self.media, self.installed))
        self.assertNotIn('version', self.status)

    def test_unknown_or_mismatched_daemon_version_is_rejected(self):
        for installed in ({}, None, [], {'version': '1.3.1'}, {'version': '1.12.0'}, {'version': 1.11}):
            with self.subTest(installed=installed), self.assertRaises(ReachyConnectionError):
                validate_wireless_daemon(self.status, self.media, installed)

    def test_wrong_simulated_or_errored_robot_is_not_ready(self):
        bad_values = [('robot_name', 'other'), ('state', 'starting'), ('wireless_version', False),
                      ('wireless_version', 'true'), ('simulation_enabled', True),
                      ('mockup_sim_enabled', True), ('error', 'motor error'), ('backend_status', {'error': 'error'}),
                      ('backend_status', None)]
        for key, value in bad_values:
            with self.subTest(key=key, value=value), self.assertRaises(ReachyConnectionError):
                validate_wireless_daemon({**self.status, key: value}, self.media, self.installed)

    def test_unavailable_or_released_media_is_not_ready(self):
        for key in ('no_media', 'media_released'):
            with self.subTest(key=key), self.assertRaises(ReachyConnectionError):
                validate_wireless_daemon({**self.status, key: True}, self.media, self.installed)
        for media in ({}, {'available': False, 'released': False, 'no_media': False},
                      {**self.media, 'released': True}, {**self.media, 'no_media': True}):
            with self.subTest(media=media), self.assertRaises(ReachyConnectionError):
                validate_wireless_daemon(self.status, media, self.installed)

    def test_external_usb_audio_needs_no_wireless_media_but_keeps_robot_checks(self):
        disabled = {**self.status, 'no_media': True, 'media_released': True}
        self.assertIsNone(validate_wireless_daemon(disabled, None, self.installed, require_media=False))
        with self.assertRaises(ReachyConnectionError):
            validate_wireless_daemon(disabled, None, self.installed)
        for change in ({'wireless_version': False}, {'state': 'stopped'}, {'simulation_enabled': True},
                       {'mockup_sim_enabled': True}, {'backend_status': {'error': 'motor unavailable'}}):
            with self.subTest(change=change), self.assertRaises(ReachyConnectionError):
                validate_wireless_daemon({**disabled, **change}, None, self.installed, require_media=False)
        with self.assertRaises(ReachyConnectionError):
            validate_wireless_daemon(disabled, None, {'version': '1.3.1'}, require_media=False)

    def test_malformed_reports_are_controlled_errors(self):
        for payload in ([], None, 'unexpected'):
            with self.subTest(payload=payload), self.assertRaises(ReachyConnectionError):
                validate_wireless_daemon(payload, self.media, self.installed)
            with self.assertRaises(ReachyConnectionError):
                validate_wireless_daemon(self.status, payload, self.installed)


    def test_supported_sdk_daemon_pairs_are_strictly_matched(self):
        for daemon_version in ('1.9.0', '1.11.0'):
            status = {**self.status, 'version': daemon_version}
            for sdk_version in ('1.9.0', '1.11.0', '1.3.1', '1.12.0', ''):
                with self.subTest(daemon=daemon_version, sdk=sdk_version):
                    if daemon_version == sdk_version:
                        validate_wireless_daemon(status, self.media, {'version': daemon_version},
                                                 sdk_version=sdk_version)
                    else:
                        with self.assertRaises(ReachyConnectionError):
                            validate_wireless_daemon(status, self.media, {'version': daemon_version},
                                                     sdk_version=sdk_version)
        with self.assertRaises(ReachyConnectionError):
            validate_wireless_daemon({**self.status, 'version': '1.9.0'}, self.media,
                                     {'version': '1.11.0'}, sdk_version='1.9.0')

    def test_19_status_proves_version_without_a_nonexistent_metadata_request(self):
        connection = MagicMock()
        connection.request.side_effect = ReachyConnectionError('HTTP 404', status=404)
        status = {**self.status, 'version': '1.9.0',
                  'backend_status': {'ready': False, 'motor_control_mode': 'disabled', 'error': None}}
        installed = read_wireless_install_source(connection, status)
        validate_wireless_daemon(status, self.media, installed, sdk_version='1.9.0')
        self.assertEqual(wireless_daemon_version(status, installed), '1.9.0')
        connection.request.assert_not_called()

    def test_111_metadata_is_still_required_and_errors_do_not_downgrade(self):
        connection = MagicMock()
        for reported in ({}, {'version': '1.11.0'}):
            with self.subTest(reported=reported):
                connection.request.return_value = self.installed
                self.assertEqual(read_wireless_install_source(connection, reported), self.installed)
                connection.request.assert_called_with('GET', '/api/update/install-source')
                for bad in ({}, [], {'version': '1.3.1'}, {'version': '1.12.0'}):
                    connection.request.return_value = bad
                    with self.assertRaises(ReachyConnectionError):
                        read_wireless_install_source(connection, reported)
                for code in (404, 503):
                    connection.request.side_effect = ReachyConnectionError('unavailable', status=code)
                    with self.assertRaises(ReachyConnectionError):
                        read_wireless_install_source(connection, reported)
                connection.request.side_effect = None


if __name__ == '__main__':
    unittest.main()
