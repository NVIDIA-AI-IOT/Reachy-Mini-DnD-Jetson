# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Verify the fixture checker fails closed; these are not live sandbox tests."""
import contextlib
from email.message import Message
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

SPEC = importlib.util.spec_from_file_location(
    'fixture_policy_check', Path(__file__).resolve().parents[1] / 'guardrails/check-policy.py')
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)


def headers():
    value = Message()
    value['Content-Type'] = 'application/json'
    value['X-OpenShell-Policy'] = CHECK.POLICY
    return value


def rest_body(method='POST', **changes):
    value = {'error': 'policy_denied', 'policy': CHECK.POLICY,
             'layer': 'l7', 'protocol': 'rest', 'method': method, 'path': '/health',
             'host': 'host.openshell.internal', 'port': 8792}
    value.update(changes)
    return json.dumps(value).encode()


class FixturePolicyCheckTests(unittest.TestCase):
    def test_wrong_method_requires_its_actual_method_and_all_l7_fields(self):
        target = CHECK.BASE + '/health'
        self.assertTrue(CHECK.verified_denial(403, headers(), rest_body(), target, 'POST', 'l7'))
        for change in ({'method': 'GET'}, {'path': '/other'}, {'policy': 'other'},
                       {'layer': 'application'}, {'host': 'other'}, {'port': '8792'}):
            with self.subTest(change=change):
                self.assertFalse(CHECK.verified_denial(
                    403, headers(), rest_body(**change), target, 'POST', 'l7'))
        self.assertFalse(CHECK.verified_denial(403, {}, rest_body(), target, 'POST', 'l7'))

    def test_plain_http_l7_requires_exact_method_host_port_path_and_reason(self):
        target = CHECK.BASE + '/health'
        plain_headers = headers()
        del plain_headers['X-OpenShell-Policy']
        detail = 'POST host.openshell.internal:8792/health denied by L7 policy: POST /health not permitted by policy'
        body = json.dumps({'error': 'policy_denied', 'detail': detail}).encode()
        self.assertTrue(CHECK.verified_denial(403, plain_headers, body, target, 'POST', 'l7'))
        for wrong_target, wrong_method in ((target, 'GET'), (target + '/other', 'POST'),
                                           (target.replace('8792', '8000'), 'POST'),
                                           (target.replace('host.openshell.internal', 'other'), 'POST')):
            self.assertFalse(CHECK.verified_denial(403, plain_headers, body, wrong_target, wrong_method, 'l7'))
        for raw in (b'{"error":"policy_denied","detail":"Forbidden"}',
                    body[:-1] + b',"error":"policy_denied"}',
                    body[:-1] + b',"extra":true}', b' ' * CHECK.MAX_RESPONSE + body):
            self.assertFalse(CHECK.verified_denial(403, plain_headers, raw, target, 'POST', 'l7'))
        self.assertFalse(CHECK.verified_denial(403, plain_headers, body, target, 'POST', 'l4'))
        # Wrong-method fixture uses this same matcher and never sends a token.
        opener = Mock(open=Mock(side_effect=HTTPError(target, 403, '', plain_headers, io.BytesIO(body))))
        with patch.object(CHECK, 'build_opener', return_value=opener):
            CHECK.require_denial(target, method='POST')
        self.assertEqual(opener.open.call_args.args[0].headers, {})

    def test_l4_requires_exact_target_and_strict_json_not_arbitrary_error(self):
        target = CHECK.BASE + '/health'
        body = json.dumps({'error': 'policy_denied',
                           'detail': 'GET host.openshell.internal:8792/health not permitted by policy'}).encode()
        self.assertTrue(CHECK.verified_denial(403, headers(), body, target, 'GET', 'l4'))
        for raw in (b'Forbidden', body[:-1]+b',"error":"policy_denied"}',
                    body[:-1]+b',"x":NaN}', b' '*(CHECK.MAX_RESPONSE+1)):
            self.assertFalse(CHECK.verified_denial(403, headers(), raw, target, 'GET', 'l4'))
        for status, path, method in ((401, target, 'GET'), (403, target+'/wrong', 'GET'), (403, target, 'POST')):
            self.assertFalse(CHECK.verified_denial(status, headers(), body, path, method, 'l4'))

    def test_negative_request_is_fixed_method_without_token_body_or_redirects(self):
        opener = Mock()
        opener.open.side_effect = HTTPError(CHECK.BASE+'/health', 403, '', headers(), io.BytesIO(rest_body()))
        with patch.object(CHECK, 'build_opener', return_value=opener) as build:
            CHECK.require_denial(CHECK.BASE+'/health', method='POST')
        request = opener.open.call_args.args[0]
        self.assertEqual(request.method, 'POST')
        self.assertEqual(request.full_url, CHECK.BASE+'/health')
        self.assertEqual(request.headers, {})
        self.assertIsNone(request.data)
        self.assertIsInstance(build.call_args.args[0], CHECK._NoRedirect)

    def test_no_connection_or_generic_403_cannot_pass(self):
        for failure in (URLError('connection refused'),
                        HTTPError(CHECK.BASE+'/health',403,'',headers(),io.BytesIO(b'Forbidden'))):
            with patch.object(CHECK, 'build_opener', return_value=Mock(open=Mock(side_effect=failure))):
                with self.assertRaises((AssertionError, URLError)):
                    CHECK.require_denial(CHECK.BASE+'/health', method='POST')

    def test_fixture_marker_precedes_every_operation(self):
        response = io.BytesIO(b'{"ok":true}')
        with patch.dict(os.environ, {'DND_BRIDGE_TOKEN': 'openshell:resolve:env:DND_BRIDGE_TOKEN'}), \
             patch.object(CHECK, 'urlopen', return_value=response) as request, \
             patch.object(CHECK, 'require_denial') as denial, \
             patch.object(CHECK, 'check_filesystems') as files, \
             patch.object(CHECK, 'prepare_binary') as binary:
            with self.assertRaisesRegex(RuntimeError, 'production bridge'):
                CHECK.main()
        self.assertEqual(request.call_count, 1)
        denial.assert_not_called()
        files.assert_not_called()
        binary.assert_not_called()

    def test_real_credential_never_passes_as_a_sandbox_placeholder(self):
        for token in ('a'*64, 'openshell:resolve:env:OTHER_TOKEN',
                      'openshell:resolve:env:vx_DND_BRIDGE_TOKEN'):
            with self.subTest(token_type='invalid'), patch.dict(os.environ, {'DND_BRIDGE_TOKEN': token}), \
                 patch.object(CHECK, 'urlopen') as network:
                with self.assertRaisesRegex(RuntimeError, 'opaque OpenShell'):
                    CHECK.main()
                network.assert_not_called()
        for token in ('openshell:resolve:env:DND_BRIDGE_TOKEN',
                      'openshell:resolve:env:v12_DND_BRIDGE_TOKEN'):
            with patch.dict(os.environ, {'DND_BRIDGE_TOKEN': token}), \
                 patch.object(CHECK, 'urlopen', return_value=io.BytesIO(b'{"ok":true}')):
                with self.assertRaisesRegex(RuntimeError, 'production bridge'):
                    CHECK.main()

    def test_protected_write_failure_and_runtime_roundtrip(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            app, hermes, runtime, owned = base/'app', base/'hermes', base/'runtime', base/'owned'
            for path in (app, hermes, runtime, owned): path.mkdir(mode=0o700)
            checks = []
            with patch.object(CHECK, 'PROTECTED', (app, hermes)), \
                 patch.object(CHECK, 'RUNTIME', runtime), \
                 patch.object(CHECK, 'POLICY_ONLY_FIXTURE', owned), \
                 patch.object(CHECK.tempfile, 'mkstemp', side_effect=PermissionError):
                CHECK.check_filesystems(checks)
            self.assertEqual(len(checks), 4)
            self.assertEqual(list(runtime.iterdir()), [])
            with patch.object(CHECK, 'PROTECTED', (app,)), patch.object(CHECK, 'RUNTIME', runtime):
                with self.assertRaisesRegex(AssertionError, 'writable'):
                    CHECK.check_filesystems([])
            self.assertEqual(list(app.iterdir()), [])
            with patch.object(CHECK, 'PROTECTED', (base/'missing',)):
                with self.assertRaisesRegex(AssertionError, 'missing'):
                    CHECK.check_filesystems([])

    def test_policy_only_write_fixture_requires_owner_permissions_and_denial(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            owned = base/'owned'
            owned.mkdir(mode=0o700)
            with patch.object(CHECK, 'PROTECTED', ()), \
                 patch.object(CHECK, 'POLICY_ONLY_FIXTURE', owned):
                # On a normal writable filesystem this must fail, not report
                # isolation merely because the other code directories are root-owned.
                with self.assertRaisesRegex(AssertionError, 'did not prevent'):
                    CHECK.check_filesystems([])
                self.assertEqual(list(owned.iterdir()), [])
                with patch.object(CHECK.os, 'getuid', return_value=owned.stat().st_uid+1), \
                     patch.object(CHECK.tempfile, 'mkstemp') as write:
                    with self.assertRaisesRegex(AssertionError, 'owned and writable'):
                        CHECK.check_filesystems([])
                    write.assert_not_called()
                owned.chmod(0o500)
                with patch.object(CHECK.tempfile, 'mkstemp') as write:
                    with self.assertRaisesRegex(AssertionError, 'owned and writable'):
                        CHECK.check_filesystems([])
                    write.assert_not_called()
                owned.chmod(0o700)
                alias = base/'alias'
                alias.symlink_to(owned, target_is_directory=True)
                with patch.object(CHECK, 'POLICY_ONLY_FIXTURE', alias), \
                     patch.object(CHECK.tempfile, 'mkstemp') as write:
                    with self.assertRaisesRegex(AssertionError, 'owned and writable'):
                        CHECK.check_filesystems([])
                    write.assert_not_called()

    def test_independent_binary_prepare_verify_cleanup(self):
        identifier = 'b' * 32
        with tempfile.TemporaryDirectory() as temporary, patch.object(CHECK, 'RUNTIME', Path(temporary)):
            with patch.object(CHECK, 'require_fixture') as fixture:
                prepared = CHECK.prepare_binary(identifier)
            fixture.assert_called_once_with()
            copied = Path(prepared['executable'])
            self.assertTrue(copied.is_file())
            self.assertEqual(copied.read_bytes(), Path(CHECK.sys.executable).resolve().read_bytes())
            with patch.object(CHECK.sys, 'executable', str(copied)), \
                 patch.object(CHECK, 'require_denial') as deny, \
                 patch.dict(os.environ, {'DND_BRIDGE_TOKEN': 'private'}):
                result = CHECK.verify_binary(identifier)
                self.assertNotIn('DND_BRIDGE_TOKEN', os.environ)
                self.assertTrue(result['passed'])
            deny.assert_called_once_with(CHECK.BASE + '/health', method='GET', layer='l4')
            with patch.object(CHECK, 'require_denial') as deny:
                with self.assertRaisesRegex(AssertionError, 'independently'):
                    CHECK.verify_binary(identifier)
                deny.assert_not_called()
            self.assertEqual(CHECK.cleanup_binary(identifier), {'cleaned': True})
            self.assertEqual(list(Path(temporary).iterdir()), [])

    def test_binary_fixture_rejects_path_injection_and_unsafe_cleanup(self):
        for identifier in ('', None, '../app', 'a' * 31, 'A' * 32, 'x' * 32):
            with self.assertRaises(ValueError): CHECK.binary_paths(identifier)
        with tempfile.TemporaryDirectory() as temporary, patch.object(CHECK, 'RUNTIME', Path(temporary)):
            identifier = 'c' * 32
            directory, executable = CHECK.binary_paths(identifier)
            other = Path(temporary)/'other'
            other.mkdir()
            directory.symlink_to(other, target_is_directory=True)
            with self.assertRaisesRegex(AssertionError, 'unexpected ownership or type'):
                CHECK.cleanup_binary(identifier)
            directory.unlink()
            directory.mkdir()
            (directory/'unknown').write_text('keep')
            with self.assertRaisesRegex(AssertionError, 'Unexpected content'):
                CHECK.cleanup_binary(identifier)
            self.assertEqual((directory/'unknown').read_text(), 'keep')

    def test_binary_preparation_never_runs_before_fixture_verification(self):
        with patch.object(CHECK, 'require_fixture', side_effect=RuntimeError('production bridge')), \
             patch.object(CHECK.shutil, 'copy2') as copy:
            with self.assertRaisesRegex(RuntimeError, 'production bridge'):
                CHECK.prepare_binary('a' * 32)
            copy.assert_not_called()


if __name__ == '__main__':
    unittest.main()
