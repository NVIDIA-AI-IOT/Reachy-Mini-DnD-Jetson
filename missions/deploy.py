#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Prepare or explicitly apply the separate simulated mission deployment.

No operation stops, deletes, or replaces the existing reachy-dnd sandbox.
Gateway changes are staged only: an operator reviews and installs the candidate.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / 'runtime/missions'
INSTALL = Path.home() / '.local/share/reachy-dnd-openshell'
SANDBOX = 'reachy-missions'
PROVIDER = 'reachy-missions'
IMAGE = 'reachy-missions:dev'


def private_ip(value):
    address = ipaddress.IPv4Address(value)
    if not any(address in ipaddress.ip_network(block) for block in
               ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
        raise ValueError('Use the exact private IPv4 gateway of the managed Docker network.')
    return str(address)


def private_write(path, value):
    """Replace private generated files atomically without following a symlink."""
    if path.is_symlink():
        raise ValueError('Refusing a symlink in the mission state directory.')
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(value)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_token():
    path = STATE / 'bridge-token'
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError('Mission token must be owned by this user and mode 0600.')
    value = path.read_text().strip()
    if not re.fullmatch(r'[0-9a-f]{64}', value):
        raise ValueError('Invalid mission token; an existing token is never silently rotated.')
    return value


def load_config():
    config = json.loads((STATE / 'config.json').read_text())
    config['host_ip'] = private_ip(config['host_ip'])
    return config


def prepare(args):
    host_ip = private_ip(args.host_ip)
    values = (args.min_deg, args.max_deg)
    if not all(math.isfinite(v) for v in values) or not 0 <= args.min_deg < args.max_deg <= 180:
        raise ValueError('Require 0 <= min-deg < max-deg <= 180 for the simulator.')
    if args.max_step_deg is not None and (not math.isfinite(args.max_step_deg) or not 0 < args.max_step_deg <= 180):
        raise ValueError('max-step-deg must be positive and at most 180.')
    if not 1 <= args.telemetry_max_age_ms <= 60000:
        raise ValueError('telemetry-max-age-ms must be between 1 and 60000.')
    if STATE.is_symlink():
        raise ValueError('Mission state must not be a symlink.')
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    STATE.chmod(0o700)
    try:
        fd = os.open(STATE / 'bridge-token', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        read_token()
    else:
        with os.fdopen(fd, 'w') as stream:
            stream.write(secrets.token_hex(32) + '\n')
    config = {
        'host_ip': host_ip, 'sandbox': SANDBOX, 'provider': PROVIDER,
        'motion_url': 'http://host.openshell.internal:8795',
        'model_url': 'http://host.docker.internal:8797/v1',
        'middleware_endpoint': f'http://{host_ip}:8796',
        'telemetry_url': 'http://127.0.0.1:8798/telemetry',
        'ui_port': 8794, 'min_deg': args.min_deg, 'max_deg': args.max_deg,
        'telemetry_max_age_ms': args.telemetry_max_age_ms,
        'max_step_deg': args.max_step_deg,
    }
    replacements = {
        '__HOST_GATEWAY_IP__': host_ip,
        '__MIN_DEG__': json.dumps(args.min_deg),
        '__MAX_DEG__': json.dumps(args.max_deg),
        '__TELEMETRY_MAX_AGE_MS__': str(args.telemetry_max_age_ms),
        '__MAX_STEP_CONFIG__': '      max_step_deg: null' if args.max_step_deg is None else f'      max_step_deg: {args.max_step_deg}',
    }
    policy = (ROOT / 'missions/policy.yaml.template').read_text()
    for key, value in replacements.items():
        policy = policy.replace(key, value)
    if re.search(r'__[A-Z_]+__', policy):
        raise ValueError('Unrendered policy placeholder.')
    fragment = (
        '# Local simulation only: no extension JWT or TLS on this bridge listener.\n'
        '[[openshell.supervisor.middleware]]\n'
        'name = "reachy-motion"\n'
        f'grpc_endpoint = "http://{host_ip}:8796"\n'
        'allow_insecure_transport = true\n'
        'max_payload_bytes = 4096\n'
        'timeout = "1s"\n'
    )
    private_write(STATE / 'config.json', json.dumps(config, indent=2) + '\n')
    private_write(STATE / 'policy.yaml', policy)
    private_write(STATE / 'gateway-middleware.toml', fragment)
    print('Prepared private mission token, endpoint config, policy, and gateway fragment. No services changed.')


def stage_gateway(path):
    """Keep an immutable content-addressed backup and an additive candidate."""
    original = path.read_text()
    parsed = tomllib.loads(original)
    fragment = (STATE / 'gateway-middleware.toml').read_text()
    requested = tomllib.loads(fragment)['openshell']['supervisor']['middleware'][0]
    extensions = parsed.get('openshell', {}).get('supervisor', {}).get('middleware', [])
    matches = [item for item in extensions if item.get('name') == 'reachy-motion']
    if len(matches) > 1 or (matches and matches[0] != requested):
        raise ValueError('Existing reachy-motion registration differs; review it instead of overwriting.')
    candidate = original if matches else original.rstrip() + '\n\n' + fragment
    tomllib.loads(candidate)
    digest = hashlib.sha256(original.encode()).hexdigest()
    backup = STATE / ('gateway.backup.' + digest[:16] + '.toml')
    if not backup.exists():
        private_write(backup, original)
    elif backup.read_text() != original:
        raise ValueError('Gateway backup content does not match its hash.')
    private_write(STATE / 'gateway.candidate.toml', candidate)
    private_write(STATE / 'gateway-source.json', json.dumps({
        'path': str(path.resolve()), 'sha256': digest, 'backup': str(backup),
    }, indent=2) + '\n')
    print('Staged gateway.candidate.toml and a private original backup. Live gateway configuration was not changed.')


def cli_environment(token=False):
    environment = dict(os.environ)
    environment['XDG_CONFIG_HOME'] = str(INSTALL / 'cli-config')
    if token:
        environment['MISSION_BRIDGE_TOKEN'] = read_token()
    return environment


def cli(*arguments, environment=None, check=True, capture=False, timeout=60):
    return subprocess.run([str(INSTALL / 'release/usr/bin/openshell'), *arguments],
                          env=environment or cli_environment(), check=check, timeout=timeout,
                          stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=subprocess.PIPE)


def provider():
    environment = cli_environment(token=True)
    profile = ROOT / 'missions/provider.yaml'
    existing = cli('provider', 'profile', 'export', PROVIDER, '-o', 'json',
                   environment=environment, check=False, capture=True)
    if existing.returncode == 0:
        registered = json.loads(existing.stdout)
        if (registered.get('id') != PROVIDER or registered.get('source') != 'user'
                or registered.get('scope') != 'workspace'):
            raise ValueError('Refusing to replace a non-workspace mission provider profile.')
        version = registered.get('resource_version')
        if type(version) is not int or version <= 0:
            raise ValueError('Provider profile lacks a valid resource version.')
        with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', prefix='mission-provider-') as updated:
            updated.write(profile.read_text().rstrip() + '\nresource_version: ' + str(version) + '\n')
            updated.flush()
            cli('provider', 'profile', 'update', PROVIDER, '-f', updated.name, environment=environment)
    else:
        # An unreachable gateway is not treated as an absent profile: lint must pass.
        cli('provider', 'profile', 'lint', '-f', str(profile), environment=environment)
        cli('provider', 'profile', 'import', '-f', str(profile), environment=environment)
    found = cli('provider', 'get', PROVIDER, environment=environment, check=False)
    if found.returncode == 0:
        cli('provider', 'update', PROVIDER, '--credential', 'MISSION_BRIDGE_TOKEN', environment=environment)
    else:
        cli('provider', 'create', '--name', PROVIDER, '--type', PROVIDER,
            '--credential', 'MISSION_BRIDGE_TOKEN', environment=environment)
    print('Configured mission provider. The token was not printed or passed in command arguments.')


def image(base_image):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./:@-]*', base_image):
        raise ValueError('Invalid base image reference.')
    # Only mission sources and release notices enter the context. No host runtime or tokens.
    with tempfile.TemporaryDirectory(prefix='reachy-missions-build-') as directory:
        shutil.copytree(ROOT / 'missions', Path(directory) / 'missions',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.env*', '*.key', '*.pem'))
        for name in ('LICENSE', 'NOTICE', 'THIRD-PARTY-NOTICES.md'):
            source = ROOT / name
            if source.is_symlink() or not source.is_file():
                raise ValueError('Release notices must be regular files: ' + name)
            shutil.copy2(source, Path(directory) / name)
        # Copy only canonical public license texts, never a whole review directory.
        # Apache's relative symlink remains valid beside the copied root LICENSE.
        licenses = Path(directory) / 'LICENSES'
        licenses.mkdir()
        for name in ('Apache-2.0.txt', 'MIT.txt', 'CC-BY-SA-4.0.txt',
                     'LicenseRef-DCO-1.1-Document.txt'):
            source = ROOT / 'LICENSES' / name
            if source.is_symlink():
                if name != 'Apache-2.0.txt' or source.readlink() != Path('../LICENSE'):
                    raise ValueError('Unexpected license symlink: ' + name)
            elif not source.is_file():
                raise ValueError('Missing canonical license text: ' + name)
            shutil.copy2(source, licenses / name, follow_symlinks=False)
        subprocess.run(['sudo', '-n', 'docker', 'build', '--pull=false', '--network=none',
                        '--build-arg', 'BASE_IMAGE=' + base_image, '-f', 'missions/Dockerfile',
                        '-t', IMAGE, directory], check=True, timeout=600)
    print('Built the separate mission image; no sandbox was restarted.')


def sandbox():
    load_config()
    existing = cli('sandbox', 'list', '--names', '--limit', '1000', capture=True)
    if SANDBOX in existing.stdout.decode().splitlines():
        print('reachy-missions already exists; left it unchanged. Use policy to apply a reviewed policy update.')
        return
    cli('sandbox', 'create', '--name', SANDBOX, '--from', IMAGE,
        '--policy', str(STATE / 'policy.yaml'), '--provider', PROVIDER,
        '--no-auto-providers', '--approval-mode', 'manual', '--cpu', '1', '--memory', '512Mi',
        '--label', 'app=reachy-missions', '--label', 'hardware=simulation',
        '--detach', '--no-tty', '--', '/usr/bin/sleep', 'infinity', timeout=180)
    print('Created reachy-missions with 1 CPU and 512 MiB. Existing D&D sandbox was not changed.')


def apply_policy():
    cli('policy', 'set', SANDBOX, '--policy', str(STATE / 'policy.yaml'),
        '--wait', '--timeout', '60', timeout=75)
    print('Applied the rendered policy to reachy-missions only.')


def serve(kind):
    config = load_config()
    environment = dict(os.environ)
    environment['MISSION_BRIDGE_TOKEN'] = read_token()
    common = ['--host', config['host_ip']]
    if kind == 'motion':
        command = ['missions.motion', *common, '--port', '8795', '--admin-port', '8798',
                   '--data-dir', str(STATE)]
    elif kind == 'middleware':
        command = ['missions.middleware', *common, '--port', '8796',
                   '--telemetry-url', config['telemetry_url'], '--data-dir', str(STATE)]
    else:
        command = ['missions.model_bridge', *common, '--port', '8797']
    os.chdir(ROOT)
    os.execve(sys.executable, [sys.executable, '-m', *command], environment)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    prep = commands.add_parser('prepare', help='Render private state; never starts services')
    prep.add_argument('--host-ip', required=True)
    prep.add_argument('--min-deg', type=float, default=0)
    prep.add_argument('--max-deg', type=float, default=60)
    step = prep.add_mutually_exclusive_group()
    step.add_argument('--max-step-deg', type=float, default=10)
    step.add_argument('--no-step-limit', dest='max_step_deg', action='store_const', const=None)
    prep.add_argument('--telemetry-max-age-ms', type=int, default=1000)
    gateway = commands.add_parser('stage-gateway', help='Write candidate and backup, never install them')
    gateway.add_argument('--gateway-config', type=Path, default=INSTALL / 'gateway/gateway.toml')
    build = commands.add_parser('image')
    build.add_argument('--base-image', default='reachy-dnd-openshell:dev')
    for name in ('provider', 'sandbox', 'policy', 'serve-motion', 'serve-middleware', 'serve-model'):
        commands.add_parser(name)
    args = parser.parse_args()
    if args.operation == 'prepare':
        prepare(args)
    elif args.operation == 'stage-gateway':
        stage_gateway(args.gateway_config)
    elif args.operation == 'image':
        image(args.base_image)
    elif args.operation.startswith('serve-'):
        serve(args.operation.removeprefix('serve-'))
    else:
        {'provider': provider, 'sandbox': sandbox, 'policy': apply_policy}[args.operation]()


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        # CLI stderr and environments may include provider data; never echo them.
        print('Mission deployment failed (' + type(exc).__name__ + '). Check prepared files, gateway availability, and service logs.',
              file=sys.stderr)
        raise SystemExit(1)
