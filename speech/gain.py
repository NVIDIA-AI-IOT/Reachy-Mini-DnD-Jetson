# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Keep Reachy's hidden USB master gain from attenuating the UI volume.

This device exposes both left/right playback controls and a separate master.
PipeWire adjusts the former; the latter can still be at -20 dB after connection.
Only the extra master is restored to unity. The UI remains the volume control.
"""
import json
import os
import re
import subprocess


def _run(arguments):
    return subprocess.run(arguments, capture_output=True, text=True, check=True,
                          timeout=3, env={**os.environ, 'LC_ALL': 'C'}).stdout


def _master_db(output):
    if "Simple mixer control 'PCM',1" not in output or 'Playback channels: Mono' not in output:
        raise RuntimeError('Reachy separate USB playback master was not found')
    match = re.search(r'Mono: Playback .*\[(-?[\d.]+)dB\]', output)
    if match is None:
        raise RuntimeError('Reachy USB playback master gain could not be read')
    return float(match.group(1))


def ensure_speaker_gain(sink):
    """Restore the connected Reachy's separate master to 0 dB, preserving UI volume.

    Resolve the current ALSA card instead of assuming USB devices keep card 3.
    Called before playback so reconnecting the robot does not restore attenuation.
    Never change the stereo controls, mute state, capture gain or another device.
    """
    devices = json.loads(_run(['pactl', '--format=json', 'list', 'sinks']))
    device = next((item for item in devices if item.get('name') == sink), None)
    properties = device.get('properties', {}) if device else {}
    if (properties.get('device.vendor.id') != '0x38fb'
            or properties.get('device.product.id') != '0x1001'):
        raise RuntimeError('Cannot identify the Reachy Mini USB speaker mixer')
    card = str(properties.get('alsa.card', ''))
    if not card.isdecimal():
        raise RuntimeError('Reachy Mini USB speaker card is unavailable')
    command = ['amixer', '-c', card]
    before = _master_db(_run([*command, 'sget', 'PCM,1']))
    after = before
    if before != 0.0:
        _run([*command, 'sset', 'PCM,1', '0dB'])
        after = _master_db(_run([*command, 'sget', 'PCM,1']))
        if after != 0.0:
            raise RuntimeError('Reachy USB playback master did not reach 0 dB')
    return {'card': int(card), 'master_before_db': before,
            'master_db': after, 'changed': before != after}
