# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

from guardrails import control


class GuardrailControlTests(unittest.TestCase):
    def test_prepare_preserves_private_token_and_renders_only_exact_address(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(control, 'STATE', Path(temporary)/'state'):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                control.prepare('172.30.0.1')
                first = control.read_token()
                control.prepare('172.30.0.1')
            self.assertEqual(control.read_token(), first)
            self.assertEqual(len(first), 64)
            self.assertNotIn(first, output.getvalue())
            policy = (control.STATE/'policy.yaml').read_text()
            self.assertIn('172.30.0.1/32', policy)
            self.assertNotIn('__HOST_GATEWAY_IP__', policy)

    def test_prepare_rejects_wildcard_public_loopback_and_network_ranges(self):
        for address in ('0.0.0.0', '127.0.0.1', '8.8.8.8', '172.30.0.0/16', '::1', 'hostname'):
            with self.subTest(address=address), self.assertRaises(ValueError):
                control.private_ip(address)

    def test_token_reader_rejects_shared_permissions_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(control, 'STATE', Path(temporary)):
            token = control.STATE/'bridge-token'
            token.write_text('a'*64+'\n')
            token.chmod(0o644)
            with self.assertRaises(ValueError): control.read_token()
            token.chmod(0o600)
            self.assertEqual(control.read_token(), 'a'*64)
            other = control.STATE/'other'
            token.rename(other)
            token.symlink_to(other)
            with self.assertRaises(ValueError): control.read_token()


class ProviderSetupTests(unittest.TestCase):
    """Model v0.0.116's duplicate-ID lint rule without any live gateway writes."""

    def setUp(self):
        self.profile_exists = False
        self.provider_exists = False
        self.commands = []
        self.updated_files = []
        self.environment = {'PATH': '/test/path', 'DND_BRIDGE_TOKEN': 'private-fixture-token'}
        self.output = io.StringIO()

    def fake_run(self, argv, *, env, check, stdout, stderr, timeout):
        command = argv[1:]
        self.commands.append(command)
        self.assertEqual(env['DND_BRIDGE_TOKEN'], self.environment['DND_BRIDGE_TOKEN'])
        self.assertEqual(env['XDG_CONFIG_HOME'], str(control.INSTALL / 'cli-config'))
        self.assertNotIn(self.environment['DND_BRIDGE_TOKEN'], argv)
        self.assertEqual(stderr, subprocess.PIPE)
        self.assertEqual(timeout, 30)
        code, output = 0, b''
        if command[:3] == ['provider', 'profile', 'export']:
            self.assertEqual(stdout, subprocess.PIPE)
            code = 0 if self.profile_exists else 1
            output = json.dumps({'id': 'reachy-dnd-bridge', 'source': 'user', 'scope': 'workspace', 'resource_version': 7}).encode()
        elif command[:3] == ['provider', 'profile', 'lint']:
            code = 1 if self.profile_exists else 0
        elif command[:3] == ['provider', 'profile', 'import']:
            code = 1 if self.profile_exists else 0
            self.profile_exists = True
        elif command[:3] == ['provider', 'profile', 'update']:
            self.assertTrue(self.profile_exists)
            self.assertEqual(command[3:5], ['reachy-dnd-bridge', '-f'])
            updated = Path(command[5])
            self.updated_files.append(updated)
            self.assertEqual(updated.read_text(),
                             (control.ROOT / 'guardrails/bridge-provider.yaml').read_text().rstrip() + '\nresource_version: 7\n')
        elif command[:2] == ['provider', 'get']:
            code = 0 if self.provider_exists else 1
        elif command[:2] == ['provider', 'create']:
            self.assertFalse(self.provider_exists)
            self.assertEqual(command[-2:], ['--credential', 'DND_BRIDGE_TOKEN'])
            self.provider_exists = True
        elif command[:2] == ['provider', 'update']:
            self.assertTrue(self.provider_exists)
            self.assertEqual(command[-2:], ['--credential', 'DND_BRIDGE_TOKEN'])
        else:
            self.fail('Unexpected provider command: ' + repr(command))
        if check and code:
            raise subprocess.CalledProcessError(code, argv)
        return subprocess.CompletedProcess(argv, code, stdout=output, stderr=b'')

    def configure(self):
        with patch.object(control.subprocess, 'run', side_effect=self.fake_run), contextlib.redirect_stdout(self.output):
            control.configure_provider(self.environment)

    def test_fresh_setup_lints_before_import_and_rerun_updates_without_duplicate_lint(self):
        self.configure()
        self.configure()
        self.assertEqual([command[:3] if command[1] == 'profile' else command[:2] for command in self.commands], [
            ['provider', 'profile', 'export'], ['provider', 'profile', 'lint'],
            ['provider', 'profile', 'import'], ['provider', 'get'], ['provider', 'create'],
            ['provider', 'profile', 'export'], ['provider', 'profile', 'update'],
            ['provider', 'get'], ['provider', 'update'],
        ])
        self.assertNotIn(self.environment['DND_BRIDGE_TOKEN'], self.output.getvalue())
        self.assertNotIn('XDG_CONFIG_HOME', self.environment)
        self.assertTrue(self.updated_files)
        self.assertTrue(all(not path.exists() for path in self.updated_files))

    def test_recovers_profile_imported_before_previous_lint_failure(self):
        self.profile_exists = True
        self.configure()
        self.assertTrue(self.provider_exists)
        self.assertEqual(self.commands[1][:3], ['provider', 'profile', 'update'])
        self.assertFalse(any(command[:3] == ['provider', 'profile', 'lint'] for command in self.commands))

    def test_failed_lint_does_not_import_or_change_provider(self):
        def fail_validation(argv, **kwargs):
            if argv[1:4] == ['provider', 'profile', 'lint']:
                raise subprocess.CalledProcessError(1, argv)
            return self.fake_run(argv, **kwargs)
        with patch.object(control.subprocess, 'run', side_effect=fail_validation), self.assertRaises(subprocess.CalledProcessError):
            control.configure_provider(self.environment)
        self.assertFalse(self.profile_exists)
        self.assertFalse(self.provider_exists)
        self.assertEqual(len(self.commands), 1)

    def test_refuses_malformed_or_non_workspace_custom_profile(self):
        for content in (b'not json', b'[]', b'{}',
                        b'{"id":"other","source":"user","scope":"workspace"}',
                        b'{"id":"reachy-dnd-bridge","source":"builtin","scope":"platform"}',
                        *[json.dumps({'id': 'reachy-dnd-bridge', 'source': 'user', 'scope': 'workspace',
                                      'resource_version': value}).encode() for value in (None, 0, -1, True, '7')]):
            with self.subTest(content=content), patch.object(control.subprocess, 'run',
                    return_value=subprocess.CompletedProcess([], 0, stdout=content)) as run, self.assertRaises(ValueError):
                control.configure_provider(self.environment)
            self.assertEqual(run.call_count, 1)

    def test_failed_profile_update_does_not_change_provider_credentials(self):
        self.profile_exists = True
        def fail_update(argv, **kwargs):
            if argv[1:4] == ['provider', 'profile', 'update']:
                self.updated_files.append(Path(argv[-1]))
                self.assertIn('resource_version: 7', self.updated_files[-1].read_text())
                raise subprocess.CalledProcessError(1, argv)
            return self.fake_run(argv, **kwargs)
        with patch.object(control.subprocess, 'run', side_effect=fail_update), self.assertRaises(subprocess.CalledProcessError):
            control.configure_provider(self.environment)
        self.assertFalse(self.provider_exists)
        self.assertEqual(len(self.commands), 1)
        self.assertTrue(self.updated_files)
        self.assertTrue(all(not path.exists() for path in self.updated_files))


if __name__ == '__main__':
    unittest.main()
