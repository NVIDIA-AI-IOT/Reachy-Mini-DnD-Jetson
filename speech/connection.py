# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Operator-selected Reachy connection, without loading the robot or ML runtime."""
from __future__ import annotations

from dataclasses import dataclass
import http.client
import ipaddress
import json
import math
import os
import re

SUPPORTED_WIRELESS_VERSIONS = ('1.9.0', '1.11.0')


class ReachyConfigError(ValueError):
    """The operator's connection settings are invalid."""


class ReachyConnectionError(RuntimeError):
    """A bounded request to the configured robot failed."""

    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


def _host(value):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ReachyConfigError('DND_REACHY_HOST must be a hostname or IP address, without a URL or port.')
    candidate = value[1:-1] if value.startswith('[') and value.endswith(']') else value
    try:
        address = ipaddress.ip_address(candidate)
        if '%' in candidate:
            raise ValueError('scoped addresses are not supported')
        return str(address)
    except ValueError:
        pass
    labels = value.rstrip('.').split('.')
    if (len(value) > 253 or all(character in '0123456789.' for character in value)
            or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                   for label in labels)):
        raise ReachyConfigError('DND_REACHY_HOST must be a hostname or IP address, without a URL or port.')
    return value.lower()


@dataclass(frozen=True)
class ReachyConnection:
    mode: str
    host: str
    port: int

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        mode = env.get('DND_REACHY_MODE', 'usb')
        if mode not in {'usb', 'wireless'}:
            raise ReachyConfigError('DND_REACHY_MODE must be usb or wireless.')
        if mode == 'usb':
            # Remote settings cannot redirect the existing Lite connection.
            return cls(mode='usb', host='127.0.0.1', port=8000)
        host = _host(env.get('DND_REACHY_HOST', 'reachy-mini.local'))
        value = env.get('DND_REACHY_PORT', '8000')
        if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,5}', value) or not 1 <= int(value) <= 65535:
            raise ReachyConfigError('DND_REACHY_PORT must be a whole number from 1 to 65535.')
        return cls(mode='wireless', host=host, port=int(value))

    @property
    def base_url(self):
        host = f'[{self.host}]' if ':' in self.host else self.host
        return f'http://{host}:{self.port}'

    def request(self, method, path, *, json_body=None, data=None, headers=None,
                timeout=3.0, max_bytes=65536):
        """Read JSON from a fixed daemon path; never use proxies or follow redirects.

        Callers supply application-owned paths. Robot addresses are only read from
        operator configuration, never from a player message or HTTP request body.
        The method also accepts bytes for the daemon's multipart WAV upload API.
        """
        if (method not in {'GET', 'POST', 'PUT', 'DELETE'} or not isinstance(path, str)
                or not re.fullmatch(r'/api/[A-Za-z0-9._~/-]+', path)
                or any(part in {'.', '..', ''} for part in path.split('/')[2:])):
            raise ReachyConnectionError('Invalid Reachy daemon request path or method.')
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or timeout <= 0
                or type(max_bytes) is not int or not 1 <= max_bytes <= 1024 * 1024):
            raise ReachyConnectionError('Invalid Reachy daemon request limits.')
        if data is not None and json_body is not None:
            raise ReachyConnectionError('Supply either JSON or upload bytes, not both.')
        request_headers = dict(headers or {})
        if any(key.lower() in {'host', 'connection', 'content-length', 'transfer-encoding'}
               for key in request_headers):
            raise ReachyConnectionError('Reachy daemon routing headers cannot be overridden.')
        if json_body is not None:
            data = json.dumps(json_body, allow_nan=False).encode('utf-8')
            request_headers['Content-Type'] = 'application/json'
        elif data is not None and not isinstance(data, bytes):
            raise ReachyConnectionError('Reachy daemon upload data must be bytes.')
        request_headers['Accept'] = 'application/json'
        connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            connection.request(method, path, body=data, headers=request_headers)
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise ReachyConnectionError(f'Reachy daemon returned HTTP {response.status}.', status=response.status)
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ReachyConnectionError('Reachy daemon response exceeded the size limit.')
            try:
                return json.loads(body) if body else {}
            except (ValueError, UnicodeError):
                raise ReachyConnectionError('Reachy daemon returned an invalid JSON response.') from None
        except (OSError, http.client.HTTPException):
            raise ReachyConnectionError('Reachy daemon is unavailable. Check its address and network connection.') from None
        finally:
            connection.close()


def read_wireless_install_source(connection, status):
    """Read installed version evidence, without checking for updates.

    Version 1.9 reports its version in daemon status and has no install-source
    route. Keep the existing metadata route for 1.11 and reports without a
    version; unrelated request failures must never become a version fallback.
    """
    if isinstance(status, dict) and status.get('version') == '1.9.0':
        return {'version': '1.9.0', 'source': 'daemon_status'}
    installed = connection.request('GET', '/api/update/install-source')
    if not isinstance(installed, dict) or installed.get('version') not in SUPPORTED_WIRELESS_VERSIONS:
        raise ReachyConnectionError('Reachy returned no supported installed daemon version.')
    wireless_daemon_version(status, installed)
    return installed


def wireless_daemon_version(status, install_source, *, sdk_version=None):
    """Require an audited daemon version and, when supplied, its matching SDK."""
    reported = status.get('version') if isinstance(status, dict) else None
    installed = install_source.get('version') if isinstance(install_source, dict) else None
    version = reported if reported is not None else installed
    if version not in SUPPORTED_WIRELESS_VERSIONS:
        raise ReachyConnectionError('Reachy Wireless requires daemon 1.9.0 or 1.11.0 for this integration.')
    if installed is not None and installed != version:
        raise ReachyConnectionError('Reachy daemon status and installation metadata report different versions.')
    if sdk_version is not None and (sdk_version not in SUPPORTED_WIRELESS_VERSIONS or sdk_version != version):
        raise ReachyConnectionError('The Wireless SDK and daemon versions must match: use 1.9.0 with 1.9.0, or 1.11.0 with 1.11.0.')
    return version


def validate_wireless_daemon(status, media_status, install_source, *, require_media=True, sdk_version=None):
    """Require a real Wireless daemon, and its speaker when selected.

    Version evidence comes from daemon status or installed metadata, never an
    update check. Only the two audited, matching SDK/daemon pairs are supported.
    External USB audio only needs robot control, so require_media=False skips the
    daemon speaker checks while keeping robot identity, state and version checks.
    """
    wireless_daemon_version(status, install_source, sdk_version=sdk_version)
    if not isinstance(status, dict) or (require_media and not isinstance(media_status, dict)):
        raise ReachyConnectionError('Reachy returned an incomplete daemon or media status.')
    backend = status.get('backend_status')
    if (status.get('robot_name') != 'reachy_mini' or status.get('state') != 'running'
            or status.get('wireless_version') is not True
            or status.get('simulation_enabled') is not False
            or status.get('mockup_sim_enabled') is not False
            or status.get('error') or not isinstance(backend, dict) or backend.get('error')):
        raise ReachyConnectionError('The configured device must be a real, running Reachy Mini Wireless daemon without errors.')
    if require_media and (status.get('no_media', False) is not False or status.get('media_released', False) is not False
            or media_status.get('available') is not True
            or media_status.get('released') is not False or media_status.get('no_media') is not False):
        raise ReachyConnectionError('Reachy Wireless audio is disabled or released to another app. Enable daemon media before starting the demo.')
