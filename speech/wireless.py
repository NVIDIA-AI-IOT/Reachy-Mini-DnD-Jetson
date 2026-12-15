# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Send one Kokoro WAV to a configured Wireless daemon; no camera/mic stream.

Uses the supported Reachy Mini 1.9.0/1.11.0 public media routes. That API acknowledges playback
requests, not audible completion. Movement duration is estimated from PCM frames.
"""
import io
import time
import uuid
import wave

from speech.motion import REST_ANTENNAS

MAX_AUDIO_SECONDS = 180
PLAYBACK_TAIL_SECONDS = .5


def wav_bytes(samples, rate):
    import numpy as np
    if type(rate) is not int or not 8000 <= rate <= 48000:
        raise ValueError('Unsupported speech sample rate')
    samples = np.asarray(samples)
    if (samples.ndim != 1 or not len(samples) or len(samples) > rate * MAX_AUDIO_SECONDS
            or not np.isfinite(samples).all()):
        raise ValueError('Speech must be finite mono audio of at most 180 seconds')
    out = io.BytesIO()
    with wave.open(out, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
    return out.getvalue(), len(samples) / rate


def _ok(result):
    if not isinstance(result, dict) or result.get('status') != 'ok':
        raise RuntimeError('Wireless Reachy did not acknowledge the audio request')


def play_wireless(samples, rate, robot, cancelled, session_id, motion=None, *,
                  connection, emit, clock=time.monotonic, sleep=time.sleep):
    """Upload a bounded WAV, play with fixed gestures, stop and remove our file.

    No retries replay a line. A failed target never falls back to a local speaker.
    Reset is checked before and after each bounded HTTP request and during audio.
    A lost network can prevent remote stop; the finite WAV still ends on its own.
    """
    if connection.mode != 'wireless':
        raise ValueError('Wireless playback requires a wireless connection')
    if cancelled():
        return
    audio, duration = wav_bytes(samples, rate)
    filename = 'reachy-dnd-' + uuid.uuid4().hex + '.wav'
    boundary = 'reachy-dnd-' + uuid.uuid4().hex
    payload = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
               f'filename="{filename}"\r\nContent-Type: audio/wav\r\n\r\n').encode()
    payload += audio + f'\r\n--{boundary}--\r\n'.encode()
    upload_attempted = False
    play_attempted = False
    started = None
    moves = 0
    neutral_robot = robot
    active_gesture = None
    try:
        if cancelled():
            return
        # Remember our generated name before sending: a timeout may occur after
        # the daemon accepted the file. Never delete a server-supplied path.
        upload_attempted = True
        result = connection.request('POST', '/api/media/sounds/upload', data=payload,
                                    headers={'Content-Type': 'multipart/form-data; boundary=' + boundary},
                                    timeout=8)
        _ok(result)
        if result.get('path') != '/tmp/reachy_mini_sounds/' + filename:
            raise RuntimeError('Wireless Reachy returned an unexpected sound path')
        if cancelled():
            return
        play_attempted = True
        _ok(connection.request('POST', '/api/media/play_sound', json_body={'file': filename}, timeout=2))
        started = clock()
        emit('audio_start', session_id=session_id, seconds=round(duration, 3),
             transport='wireless', completion='estimated',
             motion=robot is not None and motion is not None,
             antennas=robot is not None and motion is not None)
        if motion is not None:
            motion.begin()
        while not cancelled():
            elapsed = clock() - started
            if elapsed >= duration + PLAYBACK_TAIL_SECONDS:
                break
            if robot is not None and motion is not None:
                try:
                    head, antennas = motion.evaluate(elapsed)
                    robot.set_target(head=head, antennas=antennas)
                    if motion.active_name != active_gesture:
                        active_gesture = motion.active_name
                        emit('speaking_gesture', session_id=session_id, name=active_gesture)
                    moves += 1
                except Exception as exc:
                    emit('motion_error', error=str(exc))
                    robot = None
            sleep(min(.02, max(0, duration + PLAYBACK_TAIL_SECONDS - elapsed)))
    finally:
        if play_attempted:
            try:
                _ok(connection.request('POST', '/api/media/stop_sound', timeout=1))
            except Exception as exc:
                emit('audio_stop_error', session_id=session_id, error=str(exc))
            if neutral_robot is not None:
                try:
                    from reachy_mini.utils import create_head_pose
                    neutral_robot.goto_target(head=create_head_pose(), antennas=list(REST_ANTENNAS),
                                              duration=.4, body_yaw=None)
                except Exception as exc:
                    emit('motion_error', error=str(exc))
        if upload_attempted:
            try:
                _ok(connection.request('DELETE', '/api/media/sounds/' + filename, timeout=1))
            except Exception as exc:
                # 404 also covers an upload rejected before creating the file.
                if getattr(exc, 'status', None) != 404:
                    emit('audio_cleanup_error', session_id=session_id, error=str(exc))
        if started is not None:
            emit('audio_end', session_id=session_id, cancelled=cancelled(), head_updates=moves,
                 elapsed_seconds=round(clock() - started, 3), transport='wireless',
                 completion='estimated')
