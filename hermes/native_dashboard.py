# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Discover the authenticated native Hermes service without proxying its APIs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time


def configured_port(value=None):
    value = os.environ.get('DND_HERMES_DASHBOARD_PORT', '') if value is None else value
    if not value:
        return None
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError('DND_HERMES_DASHBOARD_PORT must be a TCP port.')
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError('DND_HERMES_DASHBOARD_PORT must be between 1 and 65535.')
    return port


class NativeHermesDashboard:
    def __init__(self, runtime: Path, port: int):
        self.runtime = Path(runtime)
        self.port = port

    def status(self):
        available = False
        try:
            marker = json.loads((self.runtime / 'dashboard-status.json').read_text())
            age = time.time() - marker['checked_at']
            available = (marker.get('port') == self.port and marker.get('ready') is True
                         and 0 <= age <= 15 and type(marker.get('pid')) is int
                         and marker['pid'] > 1)
            if available:
                os.kill(marker['pid'], 0)
        except (OSError, ValueError, KeyError, TypeError):
            available = False
        return {'available': available, 'mode': 'native', 'port': self.port,
                'read_only': False, 'authentication_required': True,
                'message': ('Original Hermes dashboard · sign in to this game’s sandbox profile.' if available
                            else 'The native Hermes dashboard is starting or unavailable. Try Refresh.')}

    def handle(self, path, method='GET'):
        # No administrator API is ever relayed through the public game port.
        body = json.dumps({'detail': 'Open the Hermes drawer and sign in to the native dashboard.'}).encode()
        return 403, 'application/json; charset=utf-8', body


def game_csp(host_header: str, port: int | None):
    policy = "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    if port is None:
        return policy
    # Host is used only in a CSP origin, never as a server-side fetch target.
    # Reject punctuation/whitespace that could add directives or other origins.
    match = re.fullmatch(r'(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(?::[0-9]{1,5})?', host_header)
    if not match:
        return policy
    host = match.group(1)
    return policy + f"; frame-src 'self' http://{host}:{port} https://{host}:{port}"
