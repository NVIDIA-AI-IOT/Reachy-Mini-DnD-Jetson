#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Prepare the OpenShell capability bridge without exposing its token in argv."""
import argparse
import ipaddress
import json
import os
import re
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / 'runtime/openshell'
INSTALL = Path.home() / '.local/share/reachy-dnd-openshell'
sys.path.insert(0, str(ROOT))
from scripts.config import load_environment


def private_ip(value):
    address = ipaddress.IPv4Address(value)
    if not any(address in ipaddress.ip_network(block) for block in
               ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
        raise ValueError('Use the actual private IPv4 gateway of the OpenShell Docker network.')
    return str(address)


def read_token():
    path = STATE / 'bridge-token'
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError('Bridge token must be a regular file owned by this user with mode 0600.')
    value = path.read_text().strip()
    if len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
        raise ValueError('Bridge token file is invalid; do not rotate an active provider implicitly.')
    return value


def prepare(host_ip):
    host_ip = private_ip(host_ip)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    STATE.chmod(0o700)
    path = STATE / 'bridge-token'
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        read_token()
    else:
        with os.fdopen(fd, 'w') as stream:
            stream.write(secrets.token_hex(32) + '\n')
    template = (ROOT / 'guardrails/policy.yaml.template').read_text()
    (STATE / 'policy.yaml').write_text(template.replace('__HOST_GATEWAY_IP__', host_ip))
    (STATE / 'config.json').write_text(json.dumps({'host_ip': host_ip}) + '\n')
    print('Prepared runtime/openshell policy and private token. No services were started.')



def configure_provider(environment):
    """Install/update our workspace profile, then bind its private credential.

    v0.0.116 lint checks whether an ID is available for a new import. Running it
    after import, or for an existing profile, fails with "already exists".
    Existing custom profiles instead use the gateway's validated update path.
    """
    cli = INSTALL / 'release/usr/bin/openshell'
    environment = {**environment, 'XDG_CONFIG_HOME': str(INSTALL / 'cli-config')}
    profile = ROOT / 'guardrails/bridge-provider.yaml'

    def run(*command, check=True, capture=False):
        return subprocess.run([str(cli), *command], env=environment, check=check,
                              stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=30)

    existing_profile = run('provider', 'profile', 'export', 'reachy-dnd-bridge',
                           '-o', 'json', check=False, capture=True)
    if existing_profile.returncode == 0:
        registered = json.loads(existing_profile.stdout)
        if (not isinstance(registered, dict) or registered.get('id') != 'reachy-dnd-bridge'
                or registered.get('source') != 'user' or registered.get('scope') != 'workspace'):
            raise ValueError('Expected the custom workspace bridge profile; refusing to replace another profile.')
        # The gateway requires the exported version for optimistic concurrency;
        # the checked-in template is deliberately unversioned. Never retry a
        # stale update by overriding the latest version behind the operator.
        version = registered.get('resource_version')
        if type(version) is not int or version <= 0:
            raise ValueError('Existing bridge profile has no valid resource version.')
        template = profile.read_text()
        if re.search(r'(?m)^resource_version\s*:', template):
            raise ValueError('The repository bridge profile must be unversioned.')
        # This contains only profile metadata, never credentials. The temporary
        # file is removed even when the gateway rejects the update.
        with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', prefix='dnd-provider-') as updated:
            updated.write(template.rstrip() + '\nresource_version: ' + str(version) + '\n')
            updated.flush()
            run('provider', 'profile', 'update', 'reachy-dnd-bridge', '-f', updated.name)
    else:
        # Lint is also the fail-closed reachability/validation check: an export
        # error is not assumed to mean "missing". No import happens unless lint
        # confirms that this profile can be registered in the current scope.
        run('provider', 'profile', 'lint', '-f', str(profile))
        run('provider', 'profile', 'import', '-f', str(profile))
    # The credential argument is its environment lookup KEY, never its value.
    existing = run('provider', 'get', 'reachy-dnd-bridge', check=False)
    if existing.returncode == 0:
        run('provider', 'update', 'reachy-dnd-bridge', '--credential', 'DND_BRIDGE_TOKEN')
    else:
        run('provider', 'create', '--name', 'reachy-dnd-bridge', '--type', 'reachy-dnd-bridge',
            '--credential', 'DND_BRIDGE_TOKEN')
    print('Configured endpoint-bound bridge credentials. No token was printed or put in argv.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('prepare', 'provider', 'bridge', 'fixture'))
    parser.add_argument('--host-ip', help='Managed OpenShell Docker gateway IPv4, for prepare only')
    args = parser.parse_args()
    if args.operation == 'prepare':
        if not args.host_ip:
            parser.error('prepare requires --host-ip from the managed Docker network')
        prepare(args.host_ip)
        return
    environment = load_environment()
    environment['DND_BRIDGE_TOKEN'] = read_token()
    if args.operation == 'provider':
        configure_provider(environment)
        return
    host_ip = private_ip(json.loads((STATE / 'config.json').read_text())['host_ip'])
    os.chdir(ROOT)
    os.execve(sys.executable, [sys.executable, '-m', 'guardrails.' + args.operation, '--host', host_ip], environment)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Never include credential-bearing subprocess environment or output.
        print('OpenShell preparation failed (' + type(exc).__name__ + '). Check the gateway, paths and private token file.', file=sys.stderr)
        raise SystemExit(1)
