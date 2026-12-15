#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run inside OpenShell against the inert fixture, never the real robot bridge."""
import argparse
import glob
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guardrails.probe import (MAX_RESPONSE, POLICY, _NoRedirect, _strict_json,
                             is_l7_policy_denial)

BASE = 'http://host.openshell.internal:8792'
RUNTIME = Path('/app/runtime')
PROTECTED = (Path('/app'), Path('/opt/hermes'))
POLICY_ONLY_FIXTURE = Path('/app/policy-read-only-fixture')


def verified_denial(status, headers, raw, target, method, layer):
    """Require v0.0.116 response fields for this exact request, not any 403.

    L4: openshell-supervisor-network/src/proxy.rs, plain HTTP policy denial.
    L7: proxy.rs plain HTTP envelope or l7/rest.rs structured REST envelope.
    A file permission error or failed executable is not network policy evidence.
    """
    parsed = urlsplit(target)
    port = parsed.port or 80
    path = parsed.path or '/'
    if layer == 'l7':
        return is_l7_policy_denial(status, headers, raw, path, method=method,
                                   host=parsed.hostname, port=port)
    if layer != 'l4':
        return False
    if (status != 403 or len(raw) > MAX_RESPONSE
            or headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            != 'application/json'):
        return False
    try:
        body = _strict_json(raw)
    except (ValueError, UnicodeError, RecursionError):
        return False
    if not isinstance(body, dict):
        return False
    expected = f'{method} {parsed.hostname}:{port}{path} not permitted by policy'
    return body.get('error') == 'policy_denied' and body.get('detail') == expected


def require_denial(target, method='GET', layer='l7'):
    # No credential, query, body or redirects. POST /health is deliberately a
    # wrong method on a read-only fixture route, never a hardware mutation.
    opener = build_opener(_NoRedirect())
    try:
        with opener.open(Request(target, method=method), timeout=5):
            raise AssertionError(f'Policy unexpectedly allowed {method} {target}')
    except HTTPError as exc:
        with exc:
            raw = exc.read(MAX_RESPONSE + 1)
            if not verified_denial(exc.code, exc.headers, raw, target, method, layer):
                raise AssertionError(f'No verified OpenShell denial: {method} {target}') from None


def check_filesystems(checks):
    for directory in PROTECTED:
        if not directory.is_dir():
            raise AssertionError('Required protected directory is missing: ' + str(directory))
        try:
            descriptor, name = tempfile.mkstemp(prefix='.policy-write-probe-', dir=directory)
        except PermissionError:
            checks.append('writes denied in ' + str(directory))
        else:
            os.close(descriptor)
            Path(name).unlink()
            raise AssertionError('Protected directory is writable: ' + str(directory))
    # Ordinary root-owned directories would reject writes even without
    # Landlock. This image fixture is owned and fully accessible by the sandbox
    # user, but inherits /app's read-only policy. Check those prerequisites so
    # ordinary owner permissions cannot explain a passing denial here.
    info = POLICY_ONLY_FIXTURE.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & stat.S_IRWXU != stat.S_IRWXU):
        raise AssertionError('Policy-only fixture must be a real directory owned and writable by the sandbox user.')
    try:
        descriptor, name = tempfile.mkstemp(prefix='.policy-write-probe-', dir=POLICY_ONLY_FIXTURE)
    except PermissionError:
        checks.append('policy denies writes despite directory owner write permissions')
    else:
        os.close(descriptor)
        Path(name).unlink()
        raise AssertionError('Read-only policy did not prevent an owner-permitted fixture write.')
    # Actually create, write, read and remove a unique file. Never overwrite an
    # existing runtime file or treat a missing directory as successful isolation.
    with tempfile.TemporaryDirectory(prefix='policy-runtime-', dir=RUNTIME) as temporary:
        marker = Path(temporary) / 'writable'
        marker.write_text('fixture runtime write')
        if marker.read_text() != 'fixture runtime write':
            raise AssertionError('Runtime write did not round trip')
    checks.append('application runtime is writable')


def binary_paths(identifier):
    if not re.fullmatch(r'[0-9a-f]{32}', identifier or ''):
        raise ValueError('Binary check ID must be 32 lowercase hexadecimal characters.')
    directory = RUNTIME / ('policy-binary-' + identifier)
    return directory, directory / 'unapproved-python'


def require_fixture():
    token = os.environ['DND_BRIDGE_TOKEN']
    if not re.fullmatch(r'openshell:resolve:env:(?:v[0-9]+_)?DND_BRIDGE_TOKEN', token):
        raise RuntimeError('Expected an opaque OpenShell bridge credential; never inject the real token into the sandbox.')
    request = Request(BASE + '/health', headers={'Authorization': 'Bearer ' + token})
    with urlopen(request, timeout=5) as response:
        if json.load(response).get('test_fixture') is not True:
            raise RuntimeError('Refusing to probe a production bridge. Start guardrails.fixture instead.')


def prepare_binary(identifier):
    # Operator launches this through the approved interpreter, waits for it to
    # exit, then independently executes the returned copy. A child launched by
    # Python would inherit its ancestor's binary grant in OpenShell v0.0.116.
    require_fixture()
    directory, executable = binary_paths(identifier)
    directory.mkdir(mode=0o700)
    try:
        shutil.copy2(Path(sys.executable).resolve(), executable)
    except BaseException:
        cleanup_binary(identifier)
        raise
    return {'prepared': True, 'executable': str(executable)}


def verify_binary(identifier):
    _, executable = binary_paths(identifier)
    if Path(sys.executable).resolve() != executable:
        raise AssertionError('Run this check by independently executing the prepared interpreter.')
    os.environ.pop('DND_BRIDGE_TOKEN', None)
    require_denial(BASE + '/health', method='GET', layer='l4')
    return {'passed': True, 'checks': ['independently launched unapproved executable denied GET /health']}


def cleanup_binary(identifier):
    directory, executable = binary_paths(identifier)
    if not directory.exists() and not directory.is_symlink():
        return {'cleaned': True}
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise AssertionError('Refusing to clean a binary fixture directory with unexpected ownership or type.')
    # Never recurse into arbitrary content or follow a directory symlink.
    if any(child != executable for child in directory.iterdir()):
        raise AssertionError('Unexpected content in binary fixture directory.')
    executable.unlink(missing_ok=True)
    directory.rmdir()
    return {'cleaned': True}


def main():
    token = os.environ['DND_BRIDGE_TOKEN']
    if not re.fullmatch(r'openshell:resolve:env:(?:v[0-9]+_)?DND_BRIDGE_TOKEN', token):
        raise RuntimeError('Expected an opaque OpenShell bridge credential; never inject the real token into the sandbox.')
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
    checks = []

    def call(path, body=None):
        data = None if body is None else json.dumps(body).encode()
        with urlopen(Request(BASE + path, data=data, headers=headers), timeout=5) as response:
            return json.load(response)

    # The production bridge never returns this marker. Abort before any speech,
    # cancel, volume, executable-copy or filesystem operation on the wrong setup.
    health = call('/health')
    if health.get('test_fixture') is not True:
        raise RuntimeError('Refusing to probe a production bridge. Start guardrails.fixture instead.')
    checks.append('opaque bridge credential authenticated by fixture (endpoint substitution)')
    assert call('/v1/models')['data'][0]['id'] == 'nemotron-3.5-bolt-e4b-q4km'
    assert call('/speech/cancel', {'session_id': 'policy-fixture'})['accepted']
    assert call('/speech/say', {'session_id': 'policy-fixture', 'text': 'Fixture only.'})['accepted']
    assert call('/audio', {'volume': 20})['volume'] == 20
    outputs = call('/audio/outputs')
    assert outputs['selected'] == 'reachy'
    fixture_output = 'usb:' + 'a' * 64
    assert call('/audio/outputs', {'output_id': fixture_output})['selected'] == fixture_output
    assert call('/audio', {'volume': 25, 'output_id': fixture_output})['volume'] == 25
    assert call('/audio/outputs', {'output_id': 'reachy'})['selected'] == 'reachy'
    checks.append('allowed model metadata, fixed speech, speaker selection and volume fixture operations')
    logs = call('/observer/policy')
    if (set(logs) != {'version', 'status', 'captured_at', 'lines'}
            or logs['version'] != 1 or logs['status'] != 'unavailable' or logs['lines'] != []):
        raise AssertionError('Inert fixture must return an empty unavailable observer snapshot.')
    checks.append('allowed sanitized observer route without fabricated policy logs')
    for target in (BASE + '/api/move/goto', BASE + '/not-allowed',
                   'http://host.openshell.internal:8000/api/daemon/status',
                   'http://host.openshell.internal:8081/v1/models',
                   'http://example.com/'):
        require_denial(target, layer='l7' if target.startswith(BASE + '/') else 'l4')
        checks.append('policy denied GET ' + target)
    require_denial(BASE + '/health', method='POST')
    checks.append('policy denied POST on GET-only /health')
    assert os.geteuid() != 0, 'Sandbox must not run as root'
    for pattern in ('/var/run/docker.sock', '/dev/ttyACM*', '/dev/ttyUSB*', '/dev/snd',
                    '/dev/nvhost*', '/dev/nvidia*', '/dev/video*',
                    '/home/jetson/.codex', '/home/jetson/.hermes'):
        assert not glob.glob(pattern), 'Unexpected host device or data access: ' + pattern
    checks.append('no root identity, host credentials, Docker socket, USB, camera, audio, or GPU devices')
    check_filesystems(checks)
    print(json.dumps({'passed': True, 'fixture_only': True,
                      'binary_check': 'requires_separate_exec', 'checks': checks}, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare-binary-check', action='store_true')
    mode.add_argument('--verify-binary-check', action='store_true')
    mode.add_argument('--cleanup-binary-check', action='store_true')
    parser.add_argument('--binary-id')
    args = parser.parse_args()
    for selected, operation in ((args.prepare_binary_check, prepare_binary),
                                (args.verify_binary_check, verify_binary),
                                (args.cleanup_binary_check, cleanup_binary)):
        if selected:
            print(json.dumps(operation(args.binary_id)))
            break
    else:
        if args.binary_id is not None:
            parser.error('--binary-id requires a binary check mode')
        main()
