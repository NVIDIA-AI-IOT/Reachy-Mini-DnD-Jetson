# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Explicit-endpoint Wireless control using the matching Reachy Mini 1.9.0 or 1.11.0 SDK.

The low-level SDK client only opens /ws/sdk. It neither starts camera/microphone
streams nor releases the daemon's media hardware. Audio files are delivered by
speech.wireless. Keep this SDK in a separate speech environment from Lite 1.3.1.
Linux's full SDK install also declares PyGObject build dependencies, even though
this module never loads GStreamer. Do not install a partial SDK with --no-deps.
"""
from __future__ import annotations

import argparse
from importlib import metadata
import json
import math
from numbers import Real
import sys
import time
from types import SimpleNamespace
from speech.connection import (SUPPORTED_WIRELESS_VERSIONS,
                               read_wireless_install_source, wireless_daemon_version)


SDK_VERSIONS = SUPPORTED_WIRELESS_VERSIONS


def _check_sdk_version():
    """Validate the isolated SDK version without importing or contacting it."""
    try:
        version = metadata.version('reachy-mini')
    except metadata.PackageNotFoundError:
        raise RuntimeError('Wireless control needs reachy-mini==1.9.0 or 1.11.0 in DND_SPEECH_PYTHON.') from None
    if version not in SDK_VERSIONS:
        raise RuntimeError('Wireless control requires reachy-mini==1.9.0 or 1.11.0; keep the Lite environment separate.')
    return version


def _load_sdk():
    """Keep SDK, model, and media dependencies out of the web/bridge process."""
    version = _check_sdk_version()
    from reachy_mini.io.ws_client import WSClient
    from reachy_mini.io.protocol import (
        GotoTaskRequest, SetAutomaticBodyYawCmd, SetFullTargetCmd,
        SetTorqueCmd, SetVolumeCmd,
    )
    from reachy_mini.utils.interpolation import InterpolationTechnique
    return SimpleNamespace(
        version=version,
        WSClient=WSClient, GotoTaskRequest=GotoTaskRequest,
        SetAutomaticBodyYawCmd=SetAutomaticBodyYawCmd,
        SetFullTargetCmd=SetFullTargetCmd, SetTorqueCmd=SetTorqueCmd,
        SetVolumeCmd=SetVolumeCmd, min_jerk=InterpolationTechnique.MIN_JERK,
    )


def check_sdk():
    """Fail before TTS loading if SDK control dependencies cannot import."""
    return _load_sdk().version


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError(f'{label} must be a finite number.')
    return float(value)


def _target(head, antennas, body_yaw):
    if head is None and antennas is None and body_yaw is None:
        raise ValueError('Supply a head pose, antennas, or body yaw.')
    flat_head = None
    if head is not None:
        rows = head.tolist() if hasattr(head, 'tolist') else head
        if not isinstance(rows, (list, tuple)) or len(rows) != 4 or any(
                not isinstance(row, (list, tuple)) or len(row) != 4 for row in rows):
            raise ValueError('Head pose must be a 4 by 4 matrix.')
        flat_head = [_number(value, 'Head pose') for row in rows for value in row]
    angles = None
    if antennas is not None:
        values = antennas.tolist() if hasattr(antennas, 'tolist') else antennas
        if not isinstance(values, (list, tuple)) or len(values) != 2:
            raise ValueError('Antennas must contain two angles.')
        angles = [_number(value, 'Antenna angle') for value in values]
    yaw = None if body_yaw is None else _number(body_yaw, 'Body yaw')
    return {'head': flat_head, 'antennas': angles, 'body_yaw': yaw}


class WirelessRobot:
    """Small worker-compatible adapter; every command targets one selected robot."""

    def __init__(self, connection, timeout=5):
        if connection.mode != 'wireless':
            raise ValueError('Wireless control requires an explicit wireless connection.')
        timeout = _number(timeout, 'Connection timeout')
        if not 0 < timeout <= 30:
            raise ValueError('Connection timeout must be between zero and 30 seconds.')
        self._sdk = _load_sdk()
        self._client = None
        # WSClient constructs its URL itself, so IPv6 literals need brackets.
        host = f'[{connection.host}]' if ':' in connection.host else connection.host
        client = self._sdk.WSClient(host=host, port=connection.port)
        try:
            client.wait_for_connection(timeout=timeout)
            status = client.get_status(timeout=timeout)
            if getattr(status, 'wireless_version', None) is not True:
                raise RuntimeError('The selected daemon is not a Reachy Mini Wireless.')
            status_version = {'version': getattr(status, 'version', None)}
            installed = (None if status_version['version'] is not None else
                         read_wireless_install_source(connection, status_version))
            wireless_daemon_version(status_version, installed, sdk_version=self._sdk.version)
            self._client = client
        except BaseException:
            client.disconnect()
            raise

    @property
    def client(self):
        if self._client is None:
            raise RuntimeError('Wireless control is closed.')
        return self._client

    def enable_motors(self):
        # Match the existing Lite worker: deliberate head/antenna recordings,
        # without automatically rotating the body in response to head yaw.
        self.client.send_command(self._sdk.SetAutomaticBodyYawCmd(enabled=False))
        self.client.send_command(self._sdk.SetTorqueCmd(on=True, ids=None))

    def set_target(self, head=None, antennas=None, body_yaw=None):
        target = _target(head, antennas, body_yaw)
        self.client.send_command(self._sdk.SetFullTargetCmd(**target))

    def goto_target(self, head=None, antennas=None, duration=.5, body_yaw=None):
        duration = _number(duration, 'Movement duration')
        if duration <= 0:
            raise ValueError('Movement duration must be positive.')
        target = _target(head, antennas, body_yaw)
        request = self._sdk.GotoTaskRequest(
            **target, duration=duration, method=self._sdk.min_jerk,
        )
        task_id = self.client.send_task_request(request)
        self.client.wait_for_task_completion(task_id, timeout=duration + 1.0)

    def close(self):
        client, self._client = self._client, None
        if client is not None:
            client.disconnect()


def set_volume(connection, percent):
    """Set and verify volume without the REST setter's unsolicited test sound."""
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ValueError('Volume must be a whole number from 0 to 100.')
    # The bridge applies an eight-second hard subprocess deadline because the
    # pinned SDK does not expose WebSocket handshake/close timeout arguments.
    robot = WirelessRobot(connection, timeout=1.5)
    try:
        robot.client.send_command(robot._sdk.SetVolumeCmd(volume=percent))
        deadline = time.monotonic() + 2.0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('The Wireless speaker did not confirm the requested volume.')
            state = connection.request('GET', '/api/volume/current', timeout=min(.6, remaining))
            volume = state.get('volume') if isinstance(state, dict) else None
            if type(volume) is not int or not 0 <= volume <= 100:
                raise RuntimeError('The Wireless speaker returned an invalid volume.')
            if volume == percent:
                return volume
            time.sleep(min(.05, max(0, deadline - time.monotonic())))
    finally:
        robot.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--volume', type=int, required=True, help='Speaker volume, 0 to 100.')
    args = parser.parse_args(argv)
    from speech.connection import ReachyConnection
    try:
        volume = set_volume(ReachyConnection.from_env(), args.volume)
    except Exception:
        # Daemon replies and connection exceptions must not leak into the web UI.
        print('Wireless speaker volume could not be changed. Check its connection and SDK setup.', file=sys.stderr)
        return 1
    print(json.dumps({'volume': volume}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
