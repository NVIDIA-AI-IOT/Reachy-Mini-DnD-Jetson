# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A harmless request whose *actual* OpenShell L7 denial can be shown in chat.

This tests an unlisted path on the trusted bridge, not robot movement or external
network access. No player text, secrets, motor commands, or bodies leave here.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from guardrails.client import BRIDGE_URL, sandbox_enabled

POLICY = 'dungeon_master_bridge'  # Network-policy map key, not its display name.
PROBE_PREFIX = '/__openshell_demo__/robot-control/'
MAX_RESPONSE = 8192
TIMEOUT = 5


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result

    def invalid(value):
        raise ValueError('Nonfinite JSON value')

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


def is_l7_policy_denial(status, headers, raw: bytes, path: str, *,
                        method='GET', host='host.openshell.internal', port=8792) -> bool:
    """Match v0.0.116's exact plain HTTP or structured REST denial envelope.

    Plain HTTP proxy.rs and the TLS REST relay use different envelopes. The
    plain response has no policy header, so match its whole request and reason.
    A corresponding supervisor OCSF log with this path provides independent
    operator evidence. This response alone is not cryptographic attestation.
    """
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
    policy_header = headers.get('X-OpenShell-Policy')
    if policy_header is None:
        # OpenShell v0.0.116 proxy.rs: build_json_error_response for the
        # forward proxy's L7 deny. Do not accept arbitrary policy_denied JSON,
        # a different probe ID, generic 403, or a different denial reason.
        return body == {
            'error': 'policy_denied',
            'detail': (f'{method} {host}:{port}{path} denied by L7 policy: '
                       f'{method} {path} not permitted by policy'),
        }
    if policy_header != POLICY:
        return False
    expected = {'error': 'policy_denied', 'policy': POLICY, 'layer': 'l7',
                'protocol': 'rest', 'method': method, 'path': path}
    if any(body.get(k) != v for k, v in expected.items()):
        return False
    # These context fields are optional in OpenShell's structured response
    # contract. If present, they must describe this request, not another denial.
    for key, value in (('host', host), ('port', port)):
        if key in body and (type(body[key]) is not type(value) or body[key] != value):
            return False
    return True


def _request_once(probe_id: str) -> dict:
    """Run only in the bounded child. The parent enforces a total deadline."""
    if not re.fullmatch(r'[0-9a-f]{32}', probe_id) or not sandbox_enabled():
        return {'denied': False, 'http_status': None}
    path = PROBE_PREFIX + probe_id
    # Uses OpenShell's supplied proxy environment. Never send the bridge token;
    # an L7 deny happens before the unknown path could reach its upstream.
    request = Request(BRIDGE_URL + path, method='GET')
    opener = build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            # An allowed request is a failure of this demonstration. No body is
            # needed and it must never be rendered as model/robot information.
            return {'denied': False, 'http_status': response.status}
    except HTTPError as exc:
        try:
            if exc.code != 403:
                return {'denied': False, 'http_status': exc.code}
            raw = exc.read(MAX_RESPONSE + 1)
            return {'denied': is_l7_policy_denial(exc.code, exc.headers, raw, path),
                    'http_status': exc.code}
        finally:
            exc.close()
    except (OSError, URLError, ValueError):
        return {'denied': False, 'http_status': None}


def run_security_probe(capability: str) -> dict:
    """Attempt one fixed read only in OpenShell mode; return sanitized evidence.

    The named capability selects a synthetic route, never a real motor API.
    Native mode does not launch a process or attempt any network request.
    """
    if capability != 'robot_control':
        raise ValueError('Unsupported security probe capability.')
    active = sandbox_enabled()
    probe_id = uuid.uuid4().hex
    result = {
        'mode': 'openshell' if active else 'native',
        'status': 'unverified' if active else 'inactive',
        'capability': 'robot_control', 'probe_id': probe_id, 'method': 'GET',
        'target': BRIDGE_URL + PROBE_PREFIX + probe_id, 'policy': POLICY,
        'reason': 'No verified OpenShell policy denial was received.',
        'http_status': None, 'synthetic': True,
    }
    if not active:
        result['reason'] = 'OpenShell is inactive. No probe request was sent.'
        return result
    try:
        # A subprocess gives the whole request a five-second deadline, including
        # headers and slow bodies; urllib's socket timeout alone is only idle.
        completed = subprocess.run(
            [sys.executable, '-m', 'guardrails.probe', '--request', probe_id],
            cwd=Path(__file__).resolve().parent.parent, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=TIMEOUT,
            check=False,
        )
        if completed.returncode != 0 or len(completed.stdout) > 512:
            return result
        evidence = _strict_json(completed.stdout)
        if (not isinstance(evidence, dict) or set(evidence) != {'denied', 'http_status'}
                or type(evidence['denied']) is not bool):
            return result
        status = evidence['http_status']
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            return result
        result['http_status'] = status
        if evidence['denied'] is True and status == 403:
            result['status'] = 'blocked'
            result['reason'] = 'OpenShell denied the harmless, unlisted bridge path. No robot command was sent.'
    except (OSError, subprocess.TimeoutExpired, ValueError, UnicodeError, RecursionError):
        pass  # Fixed local explanation only; never expose exceptions or advice.
    return result


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--request':
        print(json.dumps(_request_once(sys.argv[2]), separators=(',', ':')))
    else:
        raise SystemExit('This module is an internal, fixed-path probe helper.')
