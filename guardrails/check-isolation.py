#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run fixture isolation checks through independent, operator-owned CLI execs."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

ROOT = Path(__file__).resolve().parents[1]
INSTALL = Path.home()/'.local/share/reachy-dnd-openshell'
INTERPRETER = '/usr/local/bin/python3.12'
CHECKER = '/app/guardrails/check-policy.py'


def run_checks(cli, config, sandbox):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,18}', sandbox):
        raise ValueError('Invalid sandbox name.')
    environment = dict(os.environ)
    environment['XDG_CONFIG_HOME'] = str(config)
    # Credentials remain with the host gateway/provider. Never pass them in
    # command arguments or import them from the host into these exec sessions.
    environment.pop('DND_BRIDGE_TOKEN', None)

    def execute(interpreter, *args):
        command = [str(cli), 'sandbox', 'exec', '--name', sandbox,
                   '--no-tty', '--timeout', '60', '--', interpreter,
                   '-I', '-S', CHECKER, *args]
        completed = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=70, check=False)
        if completed.returncode or len(completed.stdout) > 65536:
            raise RuntimeError('Sandbox isolation check failed; inspect the sandbox policy logs.')
        try:
            result = json.loads(completed.stdout)
        except (ValueError, UnicodeError):
            raise RuntimeError('Sandbox check did not return a JSON report.') from None
        if not isinstance(result, dict):
            raise RuntimeError('Invalid sandbox check report.')
        return result

    core = execute(INTERPRETER)
    if (core.get('passed') is not True or core.get('fixture_only') is not True
            or core.get('binary_check') != 'requires_separate_exec'
            or not isinstance(core.get('checks'), list) or not core['checks']):
        raise RuntimeError('Fixture core isolation checks did not pass.')
    identifier = uuid.uuid4().hex
    expected = '/app/runtime/policy-binary-' + identifier + '/unapproved-python'
    try:
        prepared = execute(INTERPRETER, '--prepare-binary-check', '--binary-id', identifier)
        if prepared != {'prepared': True, 'executable': expected}:
            raise RuntimeError('Unexpected binary fixture result.')
        # This is deliberately a separate gateway exec, not a child of Python
        # inside the sandbox. OpenShell grants network access to descendants of
        # approved binaries, so a Python-spawned copy is not a negative test.
        binary = execute(expected, '--verify-binary-check', '--binary-id', identifier)
        if (binary.get('passed') is not True or binary.get('checks') != [
                'independently launched unapproved executable denied GET /health']):
            raise RuntimeError('Independent executable isolation check did not pass.')
    finally:
        cleaned = execute(INTERPRETER, '--cleanup-binary-check', '--binary-id', identifier)
        if cleaned != {'cleaned': True}:
            raise RuntimeError('Binary fixture cleanup failed.')
    return {'passed': True, 'fixture_only': True, 'sandbox': sandbox,
            'checks': core['checks'] + binary['checks']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--openshell', type=Path, default=INSTALL/'release/usr/bin/openshell')
    parser.add_argument('--config', type=Path, default=INSTALL/'cli-config')
    parser.add_argument('--sandbox', default='dnd-policy-check')
    parser.add_argument('--output', type=Path, default=ROOT/'runtime/openshell/policy-check.json')
    args = parser.parse_args()
    report = run_checks(args.openshell, args.config, args.sandbox)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
