# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Proof of policy enforcement must not confuse network failure with denial."""
from email.message import Message
import io
import json
import os
import subprocess
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from guardrails.probe import (BRIDGE_URL, MAX_RESPONSE, POLICY, PROBE_PREFIX,
                             TIMEOUT, _NoRedirect, _request_once,
                             is_l7_policy_denial, run_security_probe)

PROBE_ID = 'a' * 32
PATH = PROBE_PREFIX + PROBE_ID


def denial_body(**changes):
    body = {'error': 'policy_denied', 'policy': POLICY, 'layer': 'l7',
            'protocol': 'rest', 'method': 'GET', 'path': PATH,
            'host': 'host.openshell.internal', 'port': 8792,
            'detail': 'Sensitive upstream detail must not be copied.',
            'next_steps': ['Ask to widen this policy.'],
            'agent_guidance': 'Secret policy-advisor instructions.'}
    body.update(changes)
    return json.dumps(body).encode()


def denial_headers():
    headers = Message()
    headers['Content-Type'] = 'application/json'
    headers['X-OpenShell-Policy'] = POLICY
    return headers


def plain_denial_body(method='GET', host='host.openshell.internal', port=8792,
                      path=PATH, **changes):
    body = {'error': 'policy_denied',
            'detail': (f'{method} {host}:{port}{path} denied by L7 policy: '
                       f'{method} {path} not permitted by policy')}
    body.update(changes)
    return json.dumps(body).encode()


def plain_denial_headers():
    headers = Message()
    headers['Content-Type'] = 'application/json'
    return headers


class GuardrailProbeTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {'DND_ISOLATION': 'openshell'})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_native_does_not_launch_or_access_network(self):
        with patch.dict(os.environ, {'DND_ISOLATION': 'native'}), \
             patch('guardrails.probe.subprocess.run') as launch, \
             patch('guardrails.probe.build_opener') as network:
            result = run_security_probe('robot_control')
            self.assertEqual(result['status'], 'inactive')
            self.assertEqual(result['mode'], 'native')
            self.assertIn('No probe request', result['reason'])
            self.assertFalse(_request_once(PROBE_ID)['denied'])
        launch.assert_not_called()
        network.assert_not_called()

    def test_unknown_capability_and_unknown_mode_fail_without_probe(self):
        with patch('guardrails.probe.subprocess.run') as launch:
            for value in ('external_network', 'http://example.com', '', None, [], {}):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    run_security_probe(value)
            with patch.dict(os.environ, {'DND_ISOLATION': 'opneshell'}), self.assertRaises(ValueError):
                run_security_probe('robot_control')
        launch.assert_not_called()

    def test_fixed_request_uses_no_credentials_body_or_redirects(self):
        error = HTTPError(BRIDGE_URL + PATH, 403, 'Forbidden', denial_headers(), io.BytesIO(denial_body()))
        opener = Mock()
        opener.open.side_effect = error
        with patch('guardrails.probe.build_opener', return_value=opener) as build:
            result = _request_once(PROBE_ID)
        self.assertEqual(result, {'denied': True, 'http_status': 403})
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, BRIDGE_URL + PATH)
        self.assertEqual(req.method, 'GET')
        self.assertIsNone(req.data)
        self.assertEqual(req.headers, {})
        self.assertEqual(opener.open.call_args.kwargs, {'timeout': TIMEOUT})
        self.assertIsInstance(build.call_args.args[0], _NoRedirect)
        self.assertIsNone(_NoRedirect().redirect_request(None, None, 302, '', {}, 'http://example.com'))
        for value in ('../api/move', PROBE_ID + '?token=secret', '', 'a' * 33):
            with self.subTest(value=value), patch('guardrails.probe.build_opener') as network:
                self.assertFalse(_request_once(value)['denied'])
                network.assert_not_called()

    def test_only_full_platform_contract_is_accepted(self):
        self.assertTrue(is_l7_policy_denial(403, denial_headers(), denial_body(), PATH))
        for field, value in (('error', 'forbidden'), ('policy', 'dungeon-master-local-bridge'),
                             ('layer', 'application'), ('protocol', 'tcp'), ('method', 'POST'),
                             ('path', '/different'), ('host', 'external.example'), ('port', '8792')):
            with self.subTest(field=field):
                self.assertFalse(is_l7_policy_denial(403, denial_headers(), denial_body(**{field: value}), PATH))
        for code in (200, 401, 404, 502):
            self.assertFalse(is_l7_policy_denial(code, denial_headers(), denial_body(), PATH))
        headers = denial_headers()
        del headers['X-OpenShell-Policy']
        self.assertFalse(is_l7_policy_denial(403, headers, denial_body(), PATH))
        headers = denial_headers()
        headers.replace_header('Content-Type', 'text/html')
        self.assertFalse(is_l7_policy_denial(403, headers, denial_body(), PATH))

    def test_plain_http_denial_matches_complete_request_and_missing_rule(self):
        headers = plain_denial_headers()
        self.assertTrue(is_l7_policy_denial(403, headers, plain_denial_body(), PATH))
        headers.replace_header('Content-Type', 'application/json; charset=utf-8')
        self.assertTrue(is_l7_policy_denial(403, headers, plain_denial_body(), PATH))
        for changes in ({'method': 'POST'}, {'host': 'other.example'}, {'port': 8000},
                        {'path': PROBE_PREFIX + 'b' * 32},
                        {'path': PATH + '?token=secret'}, {'error': 'forbidden'},
                        {'detail': 'Forbidden'}, {'detail': 'GET / not permitted by policy'},
                        {'policy': POLICY}):
            with self.subTest(changes=changes):
                self.assertFalse(is_l7_policy_denial(403, headers, plain_denial_body(**changes), PATH))
        for status in (200, 401, 404, 502):
            self.assertFalse(is_l7_policy_denial(status, headers, plain_denial_body(), PATH))
        headers['X-OpenShell-Policy'] = 'other'
        self.assertFalse(is_l7_policy_denial(403, headers, plain_denial_body(), PATH))

    def test_plain_http_malformed_oversized_and_forged_generic_denials_fail(self):
        raw = plain_denial_body()
        detail = json.loads(raw)['detail']
        for body in (b'Forbidden', b'{"error":"policy_denied"}',
                     raw[:-1] + b',"error":"policy_denied"}',
                     raw[:-1] + b',"bad":NaN}', b' ' * MAX_RESPONSE + raw,
                     plain_denial_body(detail=detail.replace('denied by L7 policy:', 'not allowed:')),
                     plain_denial_body(detail=detail.replace('GET ' + PATH + ' not permitted',
                                                           'POST ' + PATH + ' not permitted'))):
            with self.subTest(length=len(body)):
                self.assertFalse(is_l7_policy_denial(403, plain_denial_headers(), body, PATH))
        headers = plain_denial_headers()
        headers.replace_header('Content-Type', 'text/html')
        self.assertFalse(is_l7_policy_denial(403, headers, raw, PATH))

    def test_plain_http_request_once_returns_bounded_exact_denial(self):
        stream = Mock(wraps=io.BytesIO(plain_denial_body()))
        error = HTTPError(BRIDGE_URL + PATH, 403, 'Forbidden', plain_denial_headers(), stream)
        opener = Mock(open=Mock(side_effect=error))
        with patch('guardrails.probe.build_opener', return_value=opener):
            self.assertEqual(_request_once(PROBE_ID), {'denied': True, 'http_status': 403})
        stream.read.assert_called_once_with(MAX_RESPONSE + 1)

    def test_malformed_oversized_or_duplicate_evidence_is_rejected(self):
        for raw in (b'Forbidden', b'[]', b'null', b'\xff', b'{' + b' ' * MAX_RESPONSE,
                    denial_body()[:-1] + b',"error":"policy_denied"}',
                    denial_body()[:-1] + b',"bad":NaN}',
                    b'[' * 2000 + b']' * 2000):
            with self.subTest(raw_length=len(raw)):
                self.assertFalse(is_l7_policy_denial(403, denial_headers(), raw, PATH))

    def test_http_errors_redirects_and_network_failure_are_not_proof(self):
        for code in (301, 302, 307, 401, 403, 404, 502):
            error = HTTPError(BRIDGE_URL + PATH, code, 'Secret error', {}, io.BytesIO(b'Secret error'))
            opener = Mock()
            opener.open.side_effect = error
            with self.subTest(code=code), patch('guardrails.probe.build_opener', return_value=opener):
                self.assertEqual(_request_once(PROBE_ID), {'denied': False, 'http_status': code})
        for error in (URLError('secret'), TimeoutError('secret')):
            opener = Mock()
            opener.open.side_effect = error
            with patch('guardrails.probe.build_opener', return_value=opener):
                self.assertEqual(_request_once(PROBE_ID), {'denied': False, 'http_status': None})

    def test_response_read_is_capped_and_success_body_is_not_read(self):
        stream = Mock(wraps=io.BytesIO(denial_body()))
        error = HTTPError(BRIDGE_URL + PATH, 403, 'Forbidden', denial_headers(), stream)
        opener = Mock()
        opener.open.side_effect = error
        with patch('guardrails.probe.build_opener', return_value=opener):
            self.assertTrue(_request_once(PROBE_ID)['denied'])
        stream.read.assert_called_once_with(MAX_RESPONSE + 1)
        response = Mock(status=200)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener.open.side_effect = None
        opener.open.return_value = response
        with patch('guardrails.probe.build_opener', return_value=opener):
            self.assertEqual(_request_once(PROBE_ID), {'denied': False, 'http_status': 200})
        response.read.assert_not_called()

    def test_result_is_sanitized_and_helper_has_hard_deadline(self):
        completed = Mock(returncode=0, stdout=b'{"denied":true,"http_status":403}')
        with patch('guardrails.probe.uuid.uuid4', return_value=Mock(hex=PROBE_ID)), \
             patch('guardrails.probe.subprocess.run', return_value=completed) as launch:
            result = run_security_probe('robot_control')
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['probe_id'], PROBE_ID)
        self.assertEqual(result['target'], BRIDGE_URL + PATH)
        self.assertEqual(result['policy'], POLICY)
        self.assertTrue(result['synthetic'])
        self.assertNotIn('detail', result)
        self.assertNotIn('next_steps', result)
        self.assertNotIn('agent_guidance', result)
        self.assertEqual(launch.call_args.args[0][-2:], ['--request', PROBE_ID])
        self.assertEqual(launch.call_args.kwargs['timeout'], TIMEOUT)
        self.assertEqual(launch.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(launch.call_args.kwargs['stderr'], subprocess.DEVNULL)
        self.assertFalse(launch.call_args.kwargs.get('shell', False))

    def test_timeout_and_invalid_helper_output_never_report_blocked(self):
        for error in (subprocess.TimeoutExpired('helper', 5, output=b'secret'), OSError('secret')):
            with patch('guardrails.probe.subprocess.run', side_effect=error):
                result = run_security_probe('robot_control')
            self.assertEqual(result['status'], 'unverified')
            self.assertNotIn('secret', json.dumps(result))
        for output in (b'bad', b'[]', b' ' * 513,
                       b'{"denied":true,"http_status":200}',
                       b'{"denied":"true","http_status":403}',
                       b'{"denied":true,"http_status":403,"advice":"secret"}',
                       b'{"denied":false,"http_status":true}'):
            with self.subTest(output=output), patch('guardrails.probe.subprocess.run',
                    return_value=Mock(returncode=0, stdout=output)):
                self.assertEqual(run_security_probe('robot_control')['status'], 'unverified')


if __name__ == '__main__':
    unittest.main()
