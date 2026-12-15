# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The operator runs the negative binary test in a separate gateway exec."""
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location(
    'isolation_check', Path(__file__).resolve().parents[1]/'guardrails/check-isolation.py')
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)
ID = 'a' * 32
EXECUTABLE = '/app/runtime/policy-binary-' + ID + '/unapproved-python'
CORE = {'passed': True, 'fixture_only': True, 'binary_check': 'requires_separate_exec',
        'checks': ['fixture core checks']}
PREPARED = {'prepared': True, 'executable': EXECUTABLE}
BINARY = {'passed': True, 'checks': ['independently launched unapproved executable denied GET /health']}
CLEANED = {'cleaned': True}


def response(value, code=0):
    return Mock(returncode=code, stdout=json.dumps(value).encode(), stderr=b'private diagnostics')


class IsolationCheckTests(unittest.TestCase):
    def run_check(self):
        return CHECK.run_checks(Path('/trusted/openshell'), Path('/dedicated/config'), 'fixture-sandbox')

    def test_success_uses_four_independent_execs_and_removes_host_credential(self):
        with patch.object(CHECK.uuid, 'uuid4', return_value=Mock(hex=ID)), \
             patch.dict(os.environ, {'DND_BRIDGE_TOKEN': 'never transfer this'}), \
             patch.object(CHECK.subprocess, 'run', side_effect=list(map(response, [CORE, PREPARED, BINARY, CLEANED]))) as run:
            report = self.run_check()
        self.assertTrue(report['passed'])
        self.assertEqual(report['checks'], CORE['checks'] + BINARY['checks'])
        self.assertEqual(run.call_count, 4)
        for call in run.call_args_list:
            argv = call.args[0]
            self.assertEqual(argv[:7], ['/trusted/openshell', 'sandbox', 'exec', '--name', 'fixture-sandbox', '--no-tty', '--timeout'])
            self.assertEqual(call.kwargs['env']['XDG_CONFIG_HOME'], '/dedicated/config')
            self.assertNotIn('DND_BRIDGE_TOKEN', call.kwargs['env'])
            self.assertFalse(call.kwargs.get('shell'))
        self.assertIn(EXECUTABLE, run.call_args_list[2].args[0])
        self.assertIn('--verify-binary-check', run.call_args_list[2].args[0])
        self.assertIn('--cleanup-binary-check', run.call_args_list[3].args[0])

    def test_failed_core_never_prepares_binary(self):
        for core in ({'passed': False}, dict(CORE, fixture_only=False), dict(CORE, binary_check='passed')):
            with patch.object(CHECK.subprocess, 'run', return_value=response(core)) as run:
                with self.assertRaises(RuntimeError): self.run_check()
            self.assertEqual(run.call_count, 1)

    def test_unexpected_prepare_or_failed_verify_still_cleans_up(self):
        cases = ([CORE, dict(PREPARED, executable='/usr/bin/other'), CLEANED],
                 [CORE, PREPARED, {'passed': False}, CLEANED])
        for results in cases:
            with patch.object(CHECK.uuid, 'uuid4', return_value=Mock(hex=ID)), \
                 patch.object(CHECK.subprocess, 'run', side_effect=list(map(response, results))) as run:
                with self.assertRaises(RuntimeError): self.run_check()
            self.assertIn('--cleanup-binary-check', run.call_args_list[-1].args[0])

    def test_transport_failure_or_oversized_report_never_passes(self):
        for completed in (response(CORE, code=1), Mock(returncode=0, stdout=b'bad'),
                          Mock(returncode=0, stdout=b' ' * 65537)):
            with patch.object(CHECK.subprocess, 'run', return_value=completed):
                with self.assertRaises(RuntimeError): self.run_check()

    def test_invalid_sandbox_name_cannot_start_command(self):
        with patch.object(CHECK.subprocess, 'run') as run:
            with self.assertRaises(ValueError):
                CHECK.run_checks(Path('/trusted/openshell'), Path('/config'), 'bad --flag')
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
