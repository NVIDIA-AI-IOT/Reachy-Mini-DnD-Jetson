# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Volume control for the configured USB or Wireless Reachy Mini speaker."""
import os
from pathlib import Path
import re
import subprocess
import threading

from speech.connection import ReachyConnection, ReachyConfigError, ReachyConnectionError
from speech import output


class AudioError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


_lock = threading.Lock()


def _pactl(*arguments):
    try:
        return subprocess.run(
            ['pactl', *arguments], capture_output=True, text=True, check=True,
            timeout=2, env={**os.environ, 'LC_ALL': 'C'},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise AudioError('The USB speaker is unavailable. Check its connection.') from None


def _sink():
    for line in _pactl('list', 'short', 'sinks').splitlines():
        fields = line.split()
        if len(fields) > 1 and fields[1].startswith('alsa_output.usb-') and 'Reachy_Mini_Audio' in fields[1]:
            return fields[1]
    raise AudioError('Reachy’s USB speaker is not connected.')


def _state(sink):
    percentages = re.findall(r'(\d+)%', _pactl('get-sink-volume', sink))
    mute = _pactl('get-sink-mute', sink).strip()
    if not percentages or mute not in ('Mute: yes', 'Mute: no'):
        raise AudioError('The speaker volume could not be read.')
    return {'available': True, 'volume': min(100, max(map(int, percentages))),
            'muted': mute == 'Mute: yes'}


def _connection():
    try:
        return ReachyConnection.from_env()
    except ReachyConfigError:
        raise AudioError('Reachy connection settings are invalid. Check the operator configuration.') from None


def _wireless_state(connection):
    try:
        result = connection.request('GET', '/api/volume/current', timeout=2)
    except ReachyConnectionError:
        raise AudioError('Reachy’s wireless speaker is unavailable. Check its address and network connection.') from None
    value = result.get('volume') if isinstance(result, dict) else None
    if type(value) is not int or not 0 <= value <= 100:
        raise AudioError('Reachy’s wireless speaker volume could not be read.')
    return {'available': True, 'volume': value, 'muted': value == 0}


def _set_wireless_volume(connection, value):
    # The web/bridge process stays dependency-light. Only the configured speech
    # environment imports the SDK. Unlike REST /volume/set, its control command
    # does not play a test sound over the Dungeon Master's narration.
    source = Path(os.environ.get('DND_REACHY_SOURCE', '/home/jetson/src/reachy-mini-jetson-assistant'))
    python = os.environ.get('DND_SPEECH_PYTHON', str(source / '.venv/bin/python'))
    try:
        subprocess.run([python, '-m', 'speech.wireless_control', '--volume', str(value)],
                       cwd=Path(__file__).resolve().parents[1],
                       env={**os.environ, 'DND_REACHY_MODE': 'wireless',
                            'DND_REACHY_HOST': connection.host, 'DND_REACHY_PORT': str(connection.port),
                            'NO_PROXY': '*', 'no_proxy': '*'},
                       capture_output=True, text=True, check=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        raise AudioError('Reachy’s wireless volume could not be changed. Check its connection and speech environment.') from None
    return _wireless_state(connection)


def _selected():
    try:
        return output.selected_output()
    except output.OutputError as exc:
        raise AudioError(str(exc), status=exc.status) from None


def _selected_state(selected):
    if selected['kind'] == 'usb':
        return _state(selected['sink'])
    connection = _connection()
    return _wireless_state(connection) if connection.mode == 'wireless' else _state(_sink())


def _outputs_state(inventory=None):
    inventory = output.list_outputs() if inventory is None else inventory
    # Discovery can fail even while a Wireless Reachy's own volume works.
    # Keep that explanation separate from actual selected-speaker availability.
    discovery_error = inventory.pop('error', None)
    try:
        inventory.update(_selected_state(_selected()))
    except AudioError as exc:
        inventory.update(available=False, volume=None, muted=False, error=str(exc))
    if discovery_error:
        inventory['discovery_error'] = discovery_error
    return inventory


def get_outputs():
    with _lock:
        return _outputs_state()


def select_output(output_id):
    with _lock:
        try:
            inventory = output.select_output(output_id)
        except output.OutputError as exc:
            raise AudioError(str(exc), status=exc.status) from None
        # Selection is committed even if the device disappears before readback.
        # Report that accurately instead of pretending the previous choice won.
        return _outputs_state(inventory)


def get_state():
    with _lock:
        return _selected_state(_selected())


def set_volume(value, output_id=None):
    if type(value) is not int or not 0 <= value <= 100:
        raise AudioError('Volume must be a whole number from 0 to 100.', status=400)
    if output_id is not None and (not isinstance(output_id, str) or
            not re.fullmatch(r'reachy|usb:[0-9a-f]{64}', output_id)):
        raise AudioError('Choose a speaker from the available outputs.', status=400)
    with _lock:
        selected = _selected()
        if output_id is not None and output_id != selected['id']:
            raise AudioError('The speaker changed in another window. Refresh the speaker list.', status=409)
        if selected['kind'] == 'usb':
            sink = selected['sink']
        else:
            connection = _connection()
            if connection.mode == 'wireless':
                return _set_wireless_volume(connection, value)
            sink = _sink()
        _pactl('set-sink-volume', sink, str(value) + '%')
        if value > 0:
            _pactl('set-sink-mute', sink, '0')
        return _state(sink)
