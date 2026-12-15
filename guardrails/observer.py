# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read a bounded, host-published excerpt of native OpenShell policy logs.

The game never invokes OpenShell or receives gateway credentials. An operator
collector writes a host-only snapshot; the authenticated capability bridge
serves one fixed read-only route. A readable snapshot is observation data, not
proof that this process is isolated.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import re
import stat
import time

from guardrails.client import BridgeClient, sandbox_enabled
from speech.audio import AudioError

MAX_BYTES = 32768
MAX_LINES = 40
MAX_LINE = 512
MAX_AGE_SECONDS = 20
MAX_EVENTS = 40
WINDOW_SECONDS = 600
MAX_HEALTH_CHECKS = 4096
POLICY = 'dungeon_master_bridge'
SNAPSHOT_ENV = 'DND_OPENSHELL_LOG_PATH'

# Keep only native HTTP policy events for the fixed gameplay capabilities or our
# synthetic, fixed-path probe. Never publish arbitrary URLs, queries, bodies,
# process command lines, diagnostics, or free-form denial explanations.
_PATHS = (r'/(?:health|speech/(?:health|say|cancel)|audio(?:/outputs)?|v1/(?:models|chat/completions))'
          r'|/__openshell_demo__/robot-control/[0-9a-f]{32}')
_EVENT = re.compile(
    r'^\[(?P<timestamp>\d{1,12}(?:\.\d{1,6})?)\]\s+'
    r'\[sandbox\]\s+\[OCSF\s*\]\s+\[ocsf\]\s+'
    r'HTTP:(?P<method>GET|POST)\s+\[(?P<level>INFO|LOW|MED|HIGH|CRIT|FATAL)\]\s+'
    r'(?P<action>ALLOWED|DENIED|BLOCKED)\s+'
    r'(?:/usr/local/bin/python3\.12\([1-9][0-9]{0,9}\)\s+->\s+)?'
    r'(?P=method)\s+'
    r'http://host\.openshell\.internal:8792(?P<path>' + _PATHS + r')\s+'
    r'\[policy:dungeon_master_bridge(?:\s+engine:(?P<engine>l7|opa))?\](?:\s+.*)?$'
)
_ANSI = re.compile(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]')


# Only these reviewed capabilities may leave the trusted host. A future policy
# with broader or unfamiliar fields is not summarized as this known boundary.
ALLOWED_ROUTES = frozenset({
    ('GET', '/health'), ('GET', '/speech/health'), ('GET', '/audio'),
    ('GET', '/audio/outputs'), ('GET', '/v1/models'), ('GET', '/observer/policy'),
    ('POST', '/speech/say'), ('POST', '/speech/cancel'), ('POST', '/audio'),
    ('POST', '/audio/outputs'), ('POST', '/v1/chat/completions'),
})
READ_ONLY_PATHS = frozenset({'/usr', '/lib', '/etc', '/proc', '/opt/hermes',
                           '/app', '/dev/urandom', '/var/log'})
READ_WRITE_PATHS = frozenset({'/home/sandbox', '/app/runtime', '/tmp', '/dev/null', '/dev/pts'})
_EVENT_PATH = re.compile('(?:' + _PATHS + ')')


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _native_fields(line):
    if not isinstance(line, str) or len(line) > 4096:
        return None
    line = _ANSI.sub('', line)
    line = ''.join(ch for ch in line if 32 <= ord(ch) <= 126).strip()
    match = _EVENT.fullmatch(line)
    return match.groupdict() if match else None


def sanitize_lines(lines) -> list[str]:
    """Preserve a minimal native event excerpt; discard all other log content."""
    result = []
    for line in lines:
        item = _native_fields(line)
        if item is None:
            continue
        # Never forward native free-form context, credential values, or reasons.
        excerpt = (f"[{item['timestamp']}] [sandbox] [OCSF ] [ocsf] "
                   f"HTTP:{item['method']} [{item['level']}] {item['action']} "
                   f"{item['method']} http://host.openshell.internal:8792{item['path']} "
                   f"[policy:{POLICY}]")
        if len(excerpt) <= MAX_LINE:
            result.append(excerpt)
    return result[-MAX_LINES:]


def event_kind(method, path):
    if method == 'GET' and path in ('/health', '/speech/health', '/v1/models'):
        return 'health'
    if path.startswith('/__openshell_demo__/'):
        return 'probe'
    if path.startswith('/v1/'):
        return 'model'
    if path.startswith('/speech/'):
        return 'speech'
    return 'audio'


def native_events(lines, now=None):
    """Use explicit L7 evidence once, excluding the duplicate OPA audit record."""
    now = time.time() if now is None else now
    events = []
    for line in lines:
        item = _native_fields(line)
        if item is None or item['engine'] != 'l7':
            continue
        timestamp = float(item['timestamp'])
        if not now - WINDOW_SECONDS <= timestamp <= now + 5:
            continue
        events.append({'timestamp': timestamp, 'method': item['method'], 'path': item['path'],
                       'action': item['action'], 'policy': POLICY,
                       'kind': event_kind(item['method'], item['path'])})
    return events


def _safe_paths(value, allowed):
    return (isinstance(value, list) and len(value) <= len(allowed)
            and all(isinstance(item, str) and item in allowed for item in value)
            and len(value) == len(set(value)))


def project_policy(value, checked_at=None):
    """Project a supported ACTIVE export, never a repository policy template.

    Reject unknown permissions rather than making default-deny assertions about
    them. Private addresses and provider details are validated but not exported.
    """
    checked_at = time.time() if checked_at is None else checked_at
    unsupported = {'status': 'unsupported', 'checked_at': checked_at}
    try:
        if (not isinstance(value, dict) or set(value) != {
                'version', 'filesystem_policy', 'landlock', 'process', 'network_policies'}
                or type(value['version']) is not int or value['version'] != 1):
            return unsupported
        filesystem = value['filesystem_policy']
        process = value['process']
        if (not isinstance(filesystem, dict)
                or set(filesystem) != {'include_workdir', 'read_only', 'read_write'}
                or filesystem['include_workdir'] is not False
                or not _safe_paths(filesystem['read_only'], READ_ONLY_PATHS)
                or not _safe_paths(filesystem['read_write'], READ_WRITE_PATHS)
                or value['landlock'] != {'compatibility': 'hard_requirement'}
                or process != {'run_as_user': 'sandbox', 'run_as_group': 'sandbox'}):
            return unsupported
        policies = value['network_policies']
        if not isinstance(policies, dict) or set(policies) != {POLICY}:
            return unsupported
        policy = policies[POLICY]
        if (not isinstance(policy, dict) or set(policy) != {'name', 'endpoints', 'binaries'}
                or policy['name'] != 'dungeon-master-local-bridge'
                or policy['binaries'] != [{'path': '/usr/local/bin/python3.12'}]
                or not isinstance(policy['endpoints'], list) or len(policy['endpoints']) != 1):
            return unsupported
        endpoint = policy['endpoints'][0]
        if (not isinstance(endpoint, dict) or set(endpoint) != {
                'host', 'port', 'protocol', 'enforcement', 'rules', 'allowed_ips', 'credential_binding'}
                or endpoint['host'] != 'host.openshell.internal'
                or type(endpoint['port']) is not int or endpoint['port'] != 8792
                or endpoint['protocol'] != 'rest' or endpoint['enforcement'] != 'enforce'
                or endpoint['credential_binding'] != {'provider': 'reachy-dnd-bridge'}
                or not isinstance(endpoint['allowed_ips'], list) or len(endpoint['allowed_ips']) != 1):
            return unsupported
        address = endpoint['allowed_ips'][0]
        if not isinstance(address, str) or len(address) > 18:
            return unsupported
        network = ipaddress.ip_network(address, strict=True)
        if network.version != 4 or network.prefixlen != 32 or not network.is_private:
            return unsupported
        rules = endpoint['rules']
        if not isinstance(rules, list) or len(rules) > len(ALLOWED_ROUTES):
            return unsupported
        allowed = []
        for rule in rules:
            if not isinstance(rule, dict) or set(rule) != {'allow'}:
                return unsupported
            allow = rule['allow']
            if (not isinstance(allow, dict) or set(allow) != {'method', 'path'}
                    or not isinstance(allow['method'], str) or not isinstance(allow['path'], str)
                    or (allow['method'], allow['path']) not in ALLOWED_ROUTES):
                return unsupported
            allowed.append({'method': allow['method'], 'path': allow['path']})
        if len({(item['method'], item['path']) for item in allowed}) != len(allowed):
            return unsupported
        # The digest identifies the complete validated export, including private
        # binding changes, without publishing the host's address or provider data.
        fingerprint = hashlib.sha256(json.dumps(value, sort_keys=True,
                                                separators=(',', ':')).encode()).hexdigest()
        return {'status': 'available', 'checked_at': checked_at, 'fingerprint': fingerprint,
                'name': POLICY, 'endpoint': 'host.openshell.internal:8792',
                'allowed': sorted(allowed, key=lambda item: (item['method'], item['path'])),
                'filesystem': {'read_only': sorted(filesystem['read_only']),
                               'read_write': sorted(filesystem['read_write']),
                               'landlock': 'hard_requirement'},
                'process': {'user': 'sandbox', 'group': 'sandbox'}, 'default_deny': True}
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return unsupported


def _empty_activity(now=None):
    return {'health_checks': 0, 'window_seconds': WINDOW_SECONDS,
            'observed_since': time.time() if now is None else now}


def _result(mode, status, message, lines=None, captured_at=None, *,
            policy=None, events=None, activity=None):
    return {'mode': mode, 'status': status, 'message': message,
            'lines': lines or [], 'captured_at': captured_at,
            'policy': policy or {'status': 'unavailable'}, 'events': events or [],
            'activity': activity or _empty_activity()}


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate snapshot field')
        result[key] = value
    return result


def _unavailable_snapshot() -> dict:
    return {'version': 1, 'status': 'unavailable', 'captured_at': time.time(), 'lines': []}


def _validate_policy(value, captured_at):
    if not isinstance(value, dict):
        return {'status': 'unavailable'}
    if value == {'status': 'unavailable'}:
        return value
    status = value.get('status')
    checked = value.get('checked_at')
    if not _number(checked) or not captured_at - MAX_AGE_SECONDS <= checked <= captured_at + 5:
        return {'status': 'unavailable'}
    if status == 'unsupported' and set(value) == {'status', 'checked_at'}:
        return {'status': status, 'checked_at': checked}
    fields = {'status', 'checked_at', 'fingerprint', 'name', 'endpoint', 'allowed',
              'filesystem', 'process', 'default_deny'}
    if (status != 'available' or set(value) != fields
            or value['name'] != POLICY or value['endpoint'] != 'host.openshell.internal:8792'
            or not isinstance(value['fingerprint'], str)
            or re.fullmatch('[0-9a-f]{64}', value['fingerprint']) is None
            or value['default_deny'] is not True
            or value['process'] != {'user': 'sandbox', 'group': 'sandbox'}):
        return {'status': 'unavailable'}
    filesystem = value['filesystem']
    if (not isinstance(filesystem, dict) or set(filesystem) != {'read_only', 'read_write', 'landlock'}
            or filesystem['landlock'] != 'hard_requirement'
            or not _safe_paths(filesystem['read_only'], READ_ONLY_PATHS)
            or not _safe_paths(filesystem['read_write'], READ_WRITE_PATHS)):
        return {'status': 'unavailable'}
    allowed = value['allowed']
    if not isinstance(allowed, list) or len(allowed) > len(ALLOWED_ROUTES):
        return {'status': 'unavailable'}
    for rule in allowed:
        if (not isinstance(rule, dict) or set(rule) != {'method', 'path'}
                or not isinstance(rule['method'], str) or not isinstance(rule['path'], str)
                or (rule['method'], rule['path']) not in ALLOWED_ROUTES):
            return {'status': 'unavailable'}
    if len({(rule['method'], rule['path']) for rule in allowed}) != len(allowed):
        return {'status': 'unavailable'}
    return {**value, 'allowed': [dict(rule) for rule in allowed],
            'filesystem': {**filesystem, 'read_only': list(filesystem['read_only']),
                           'read_write': list(filesystem['read_write'])}, 'process': dict(value['process'])}


def validate_snapshot(value) -> dict:
    """Validate at both boundaries, supporting old collectors during upgrades."""
    base = {'version', 'status', 'captured_at', 'lines'}
    if (not isinstance(value, dict) or type(value.get('version')) is not int
            or value['version'] not in (1, 2)
            or set(value) != (base if value['version'] == 1 else base | {'policy', 'events', 'activity'})
            or value['status'] not in ('available', 'unavailable')
            or not _number(value['captured_at'])
            or not isinstance(value['lines'], list) or len(value['lines']) > MAX_LINES
            or any(not isinstance(line, str) or len(line) > MAX_LINE for line in value['lines'])):
        return _unavailable_snapshot()
    captured = value['captured_at']
    if not -5 <= time.time() - captured <= MAX_AGE_SECONDS:
        return _unavailable_snapshot()
    if value['version'] == 1:
        if value['status'] != 'available':
            return _unavailable_snapshot()
        return {'version': 1, 'status': 'available', 'captured_at': captured,
                'lines': sanitize_lines(value['lines'])}
    events = value['events']
    activity = value['activity']
    if (not isinstance(events, list) or len(events) > MAX_EVENTS
            or not isinstance(activity, dict)
            or set(activity) != {'health_checks', 'window_seconds', 'observed_since'}
            or type(activity['health_checks']) is not int
            or not 0 <= activity['health_checks'] <= MAX_HEALTH_CHECKS
            or type(activity['window_seconds']) is not int or activity['window_seconds'] != WINDOW_SECONDS
            or not _number(activity['observed_since'])
            or not captured - WINDOW_SECONDS <= activity['observed_since'] <= captured + 5):
        return _unavailable_snapshot()
    clean_events = {}
    for event in events:
        if (not isinstance(event, dict) or set(event) != {
                'timestamp', 'method', 'path', 'action', 'policy', 'kind'}
                or not _number(event['timestamp'])
                or not captured - WINDOW_SECONDS <= event['timestamp'] <= captured + 5
                or event['method'] not in ('GET', 'POST')
                or event['action'] not in ('ALLOWED', 'DENIED', 'BLOCKED')
                or event['policy'] != POLICY or not isinstance(event['path'], str)
                or _EVENT_PATH.fullmatch(event['path']) is None
                or event['kind'] != event_kind(event['method'], event['path'])
                or (event['kind'] == 'health' and event['action'] == 'ALLOWED')):
            return _unavailable_snapshot()
        key = (event['timestamp'], event['method'], event['path'], event['action'])
        clean_events[key] = dict(event)
    return {'version': 2, 'status': value['status'], 'captured_at': captured,
            'lines': sanitize_lines(value['lines']),
            'policy': _validate_policy(value['policy'], captured),
            'events': sorted(clean_events.values(), key=lambda event: event['timestamp']),
            'activity': dict(activity)}


def read_host_snapshot() -> dict:
    """Host bridge only: read the collector's configured fixed file, never the CLI.

    The path is operator configuration, not a route/body/query parameter. No
    snapshot directory, CLI configuration or gateway credential is mounted into
    the sandbox. The bridge applies this reader independently of DND_ISOLATION.
    """
    path = os.environ.get(SNAPSHOT_ENV, '')
    if not path or not os.path.isabs(path):
        return _unavailable_snapshot()
    descriptor = None
    try:
        # O_NONBLOCK prevents special files from hanging before fstat rejects
        # them. O_NOFOLLOW rejects a swapped final symlink.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            return _unavailable_snapshot()
        raw = os.read(descriptor, MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return _unavailable_snapshot()
        return validate_snapshot(json.loads(raw, object_pairs_hook=_strict_object))
    except (OSError, ValueError, UnicodeError, RecursionError, TypeError, OverflowError):
        return _unavailable_snapshot()
    finally:
        if descriptor is not None:
            os.close(descriptor)


def read_snapshot() -> dict:
    """Game reader: use one fixed bridge capability; never read host paths."""
    if not sandbox_enabled():
        return _result('native', 'inactive',
                       'OpenShell is not enabled for this app. No live policy evidence is available.')
    missing = _result('openshell', 'unavailable',
                      'Native OpenShell evidence is unavailable. No enforcement claim can be made from this view.')
    try:
        value = validate_snapshot(BridgeClient().policy_snapshot())
        if value['version'] == 1:
            if value['status'] != 'available':
                return missing
            lines = value['lines']
            message = ('Native OpenShell policy log excerpts; the active policy summary is not available yet.'
                       if lines else 'The native log feed is available. No matching bridge policy events are in this excerpt.')
            return _result('openshell', 'available', message, lines, value['captured_at'])
        if value['status'] == 'available':
            message = ('Active policy configuration and recent native L7 decisions are shown separately. '
                       'Routine health checks are grouped below.')
        else:
            message = ('The native log feed is currently unavailable. Retained events are previous observations; '
                       'configuration alone does not demonstrate enforcement.')
        return _result('openshell', value['status'], message, value['lines'], value['captured_at'],
                       policy=value['policy'], events=value['events'], activity=value['activity'])
    except (AudioError, ValueError, TypeError, RecursionError, OverflowError):
        return missing
