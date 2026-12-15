# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Select one host audio output using opaque IDs, independently of the adventure.

Only physical USB sinks are offered beside Reachy's normal USB/Wireless speaker.
The UI never supplies a PulseAudio sink name, device path, or network address.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unicodedata


ROOT = Path(__file__).resolve().parents[1]
SELECTION_PATH = ROOT / 'runtime/audio-output.json'
MAX_USB_OUTPUTS = 32  # Fits the bridge limit even with escaped Unicode labels.
_lock = threading.Lock()
_REACHY = {'id': 'reachy', 'label': 'Reachy Mini'}


class OutputError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def _valid_id(value):
    return isinstance(value, str) and (value == 'reachy' or re.fullmatch(r'usb:[0-9a-f]{64}', value) is not None)


def _label(value):
    if not isinstance(value, str):
        return 'USB speaker'
    # Device descriptions are display data. Remove control/format characters,
    # collapse whitespace, and bound the label before passing it to the UI.
    value = ''.join(' ' if unicodedata.category(character).startswith('C') else character for character in value)
    return ' '.join(value.split())[:100] or 'USB speaker'


def _discover():
    try:
        result = subprocess.run(['pactl', '--format=json', 'list', 'sinks'],
                                capture_output=True, text=True, check=True, timeout=2,
                                env={**os.environ, 'LC_ALL': 'C'})
        if len(result.stdout) > 1024 * 1024:
            raise ValueError('sink inventory is too large')
        sinks = json.loads(result.stdout)
        if not isinstance(sinks, list):
            raise ValueError('sink inventory must be a list')
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        raise OutputError('USB speakers could not be listed. Check the Jetson audio session.') from None

    outputs = {}
    for sink in sinks:
        if not isinstance(sink, dict):
            continue
        name = sink.get('name')
        if (not isinstance(name, str) or not name or len(name) > 512
                or any(unicodedata.category(character).startswith('C') for character in name)):
            continue
        properties = sink.get('properties')
        properties = properties if isinstance(properties, dict) else {}
        lower_name = name.lower()
        if properties.get('device.bus') != 'usb' and not lower_name.startswith('alsa_output.usb-'):
            continue
        texts = [name, sink.get('description', '')] + [properties.get(key, '') for key in
                 ('device.description', 'device.product.name', 'alsa.card_name', 'alsa.name',
                  'device.api', 'device.class', 'device.form_factor')]
        description = ' '.join(value for value in texts if isinstance(value, str)).lower()
        normalized = re.sub(r'[^a-z0-9]', '', description)
        if ('reachyminiaudio' in normalized or 'hdmi' in description
                or 'bluetooth' in description or properties.get('device.api') in ('bluez', 'bluez5', 'raop', 'rtp', 'tunnel')
                or properties.get('device.class') in ('filter', 'abstract')
                or properties.get('device.form_factor') == 'internal'
                or properties.get('node.virtual') in (True, 'true', '1')
                or lower_name.startswith(('bluez_', 'bluez.', 'tunnel.', 'tunnel_', 'rtp_', 'rtp.', 'raop_', 'raop.'))):
            continue
        identity = 'usb:' + hashlib.sha256(name.encode('utf-8')).hexdigest()
        label = _label(sink.get('description') or properties.get('device.description'))
        outputs[identity] = {'id': identity, 'label': label, 'sink': name}
    return sorted(outputs.values(), key=lambda item: (item['label'].casefold(), item['id']))


def _read_selection():
    try:
        with SELECTION_PATH.open('r', encoding='utf-8') as saved:
            data = saved.read(4097)
        if len(data) > 4096:
            raise ValueError('selection is too large')
        data = json.loads(data)
        if (not isinstance(data, dict) or type(data.get('version')) is not int or data.get('version') != 1
                or not _valid_id(data.get('selected'))):
            raise ValueError('invalid selection')
        return data['selected']
    except FileNotFoundError:
        return 'reachy'
    except (OSError, ValueError, UnicodeError):
        raise OutputError('Speaker selection settings could not be read. Choose an output again.') from None


def _write_selection(identity):
    temporary = None
    try:
        SELECTION_PATH.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=SELECTION_PATH.parent,
                                         prefix='.audio-output-', suffix='.tmp', delete=False) as saved:
            temporary = Path(saved.name)
            os.fchmod(saved.fileno(), 0o600)
            json.dump({'version': 1, 'selected': identity}, saved)
            saved.write('\n')
            saved.flush()
            os.fsync(saved.fileno())
        os.replace(temporary, SELECTION_PATH)
    except OSError:
        raise OutputError('Speaker selection could not be saved. Check the Jetson runtime directory.') from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _inventory(selected, selection_error=None):
    error = selection_error
    try:
        devices = _discover()
    except OutputError as exc:
        devices = []
        error = error or str(exc)
    visible = devices[:MAX_USB_OUTPUTS]
    if len(devices) > MAX_USB_OUTPUTS:
        chosen = next((item for item in devices if item['id'] == selected), None)
        if chosen is not None and not any(item['id'] == selected for item in visible):
            visible[-1] = chosen
        error = error or f'More than {MAX_USB_OUTPUTS} USB outputs were found. Showing {MAX_USB_OUTPUTS}, including the selected speaker; disconnect unused devices to see others.'
    options = [dict(_REACHY), *({'id': item['id'], 'label': item['label']} for item in visible)]
    if selected not in {None, 'reachy'} and not any(item['id'] == selected for item in devices):
        error = error or 'The selected USB speaker is unavailable. Reconnect it or choose another output.'
    return {'selected': selected, 'outputs': options, **({'error': error} if error else {})}


def list_outputs():
    """List currently connected choices while retaining any missing selection."""
    with _lock:
        try:
            selected = _read_selection()
            error = None
        except OutputError as exc:
            selected, error = None, str(exc)
        return _inventory(selected, error)


def selection_id():
    """Read the saved choice without probing devices; used during worker startup."""
    with _lock:
        return _read_selection()


def selected_output():
    """Resolve an exact live USB sink, or fail; never fall back after unplugging."""
    with _lock:
        identity = _read_selection()
        if identity == 'reachy':
            return {'id': identity, 'kind': 'reachy'}
        for output in _discover():
            if output['id'] == identity:
                return {'id': identity, 'kind': 'usb', 'sink': output['sink']}
        raise OutputError('The selected USB speaker is unavailable. Reconnect it or choose another output.')


def select_output(identity):
    """Persist only Reachy or a currently discovered opaque USB ID."""
    if not _valid_id(identity):
        raise OutputError('Choose Reachy Mini or a listed USB speaker.', status=400)
    with _lock:
        if identity != 'reachy' and not any(item['id'] == identity for item in _discover()):
            raise OutputError('That USB speaker is unavailable. Refresh the outputs and choose a connected speaker.')
        _write_selection(identity)
        return _inventory(identity)
