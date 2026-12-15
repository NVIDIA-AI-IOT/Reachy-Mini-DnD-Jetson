#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kokoro speech on a USB or Wireless Reachy, with head movement during playback.

Uses the Kokoro/PCM playback approach from NVIDIA-AI-IOT/reachy-mini-jetson-assistant.
Runs in the configured speech environment. Optional face tracking receives video
without a UI or microphone and shares the speaking-motion controller.
"""
from guardrails.content import guard_text

import argparse
import json
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import textwrap
import time
import wave
from datetime import datetime, timezone

from speech.motion import REST_ANTENNAS, SpeakingMotion
from speech.cues import valid_cue
from speech.gain import ensure_speaker_gain
from speech.text import spoken_text
from speech.synthesis import MAX_PHRASE_CHARACTERS, create_parts
from speech.phonemizer import SpeechCancelled
from speech.connection import ReachyConnection, read_wireless_install_source, validate_wireless_daemon
from speech.output import OutputError, selected_output, selection_id
from speech.tracking_runtime import TrackingShutdownError


def event(kind, **data):
    print(json.dumps({'event': kind, 'time': datetime.now(timezone.utc).isoformat(), **data}), flush=True)


def load_tts(source, provider):
    from speech.process_boundary import install_boundary
    from speech.phonemizer import PhonemizerProcess
    install_boundary('synthesis')
    from speech.onnx_synthesis import OnnxKokoro
    phonemizer = PhonemizerProcess()
    phonemizer.start()
    try:
        return _load_tts(source, provider, phonemizer, OnnxKokoro)
    except BaseException:
        phonemizer.close()
        raise


def _load_tts(source, provider, phonemizer, adapter):
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    options.log_severity_level = 3
    providers = ['CPUExecutionProvider']
    if provider == 'cuda':
        providers = [('CUDAExecutionProvider', {'arena_extend_strategy': 'kSameAsRequested',
                      'gpu_mem_limit': 768 * 1024 * 1024, 'cudnn_conv_algo_search': 'HEURISTIC',
                      'cudnn_conv_use_max_workspace': '0'})]
    voices = source / 'voices'
    session = ort.InferenceSession(str(voices / 'kokoro-v1.0.onnx'), sess_options=options, providers=providers)
    actual = session.get_providers()[0]
    if provider == 'cuda' and actual != 'CUDAExecutionProvider':
        raise RuntimeError(f'CUDA TTS requested but actual provider is {actual}')
    return adapter(session, voices / 'voices-v1.0.bin', phonemizer), actual


def audit_tts(kokoro, report_path=None, *, cancelled=lambda: False):
    """Inspect both live processes after lazy native libraries have loaded."""
    from speech.process_boundary import assert_clean
    report = {'synthesis': assert_clean('synthesis'), 'phonemizer': kokoro.phonemizer.audit(cancelled=cancelled)}
    if report_path:
        Path(report_path).write_text(json.dumps(report, indent=2) + '\n')
    event('speech_isolation', **report)
    return report


def connect_robot(connection=None):
    connection = connection or ReachyConnection.from_env()
    if connection.mode == 'wireless':
        from speech.wireless_control import WirelessRobot
        robot = WirelessRobot(connection)
        try:
            from reachy_mini.utils import create_head_pose
            robot.enable_motors()
            robot.goto_target(head=create_head_pose(), antennas=list(REST_ANTENNAS), duration=1.5, body_yaw=None)
            return robot
        except Exception:
            robot.close()
            raise
    from reachy_mini import ReachyMini
    from reachy_mini.utils import create_head_pose
    robot = ReachyMini(robot_name='reachy_mini', connection_mode='localhost_only',
                       spawn_daemon=False, media_backend='no_media', automatic_body_yaw=False, timeout=5)
    robot.enable_motors()
    robot.goto_target(head=create_head_pose(), antennas=list(REST_ANTENNAS), duration=1.5, body_yaw=None)
    return robot


def speaker_sink():
    output = subprocess.check_output(['pactl', 'list', 'short', 'sinks'], text=True, timeout=3)
    for line in output.splitlines():
        fields = line.split()
        if len(fields) > 1 and 'Reachy_Mini_Audio' in fields[1]:
            return fields[1]
    raise RuntimeError('Reachy Mini USB speaker is not connected')


# Use the same minimum silence after every DM message, inside or across replies.
DM_PAUSE_SECONDS = 1.0


def synthesize(kokoro, text, voice, speed, lang, cancelled=lambda: False):
    """Keep GPU working memory small; join short phrases into one spoken reply."""
    import numpy as np
    audio = []
    rate = 24000
    # The app separates committed DM messages with a blank line. Preserve that
    # boundary before sentence splitting or wrapping collapses the whitespace.
    for paragraph in re.split(r'\n\s*\n', spoken_text(text).strip()):
        first_phrase = True
        for sentence in re.split(r'(?<=[.!?;])\s+', paragraph.strip()):
            for phrase in textwrap.wrap(sentence, width=MAX_PHRASE_CHARACTERS,
                                        break_long_words=True, break_on_hyphens=False):
                for samples, rate in create_parts(
                        kokoro, phrase, voice, speed, lang, cancelled,
                        lambda **data: event('synthesis_retry', **data)):
                    if audio:
                        # Message pauses replace the internal phrase gap rather
                        # than stacking with it. Retry parts stay in this message.
                        gap = DM_PAUSE_SECONDS if first_phrase else .09
                        audio.append(np.zeros(int(rate * gap), dtype=np.float32))
                    audio.append(samples)
                    first_phrase = False
                if cancelled():
                    return None, rate
    return (np.concatenate(audio) if audio else None), rate


def play(samples, rate, robot, cancelled, session_id, motion=None, *, sink=None, gainenabled=True):
    import numpy as np
    duration = len(samples) / rate
    pinned_output = sink is not None
    # A file gives paplay ownership of its stream so cancellation can stop it promptly.
    with tempfile.NamedTemporaryFile(prefix='reachy-dm-', suffix='.wav') as temporary:
        with wave.open(temporary.name, 'wb') as wav:
            wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(rate)
            wav.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
        if cancelled():
            return
        if motion is not None:
            motion.begin()
        if sink is None:
            sink = speaker_sink()
        elif not isinstance(sink, str) or not sink:
            raise OutputError('The selected USB speaker is unavailable.')
        if gainenabled:
            try:
                gain = ensure_speaker_gain(sink)
                if gain['changed']:
                    event('audio_gain', **gain)
            except Exception as exc:
                event('audio_gain_error', error=str(exc))
        if cancelled():
            return
        arguments = ['paplay', '--device=' + sink, '--volume=65536']
        if pinned_output:
            # PipeWire/WirePlumber honors these per-stream properties: removal
            # of this target ends the stream instead of using the default sink.
            # Native PulseAudio may ignore them; no global audio policy changes.
            arguments += ['--property=node.dont-reconnect=true',
                          '--property=node.dont-fallback=true']
        for attempt in (1, 2):
            try:
                _play_file(temporary.name, arguments, duration, robot, cancelled,
                           session_id, motion, sink=sink, attempt=attempt)
                return
            except PlaybackError as exc:
                if cancelled():
                    return
                # A USB reconnect can kill a newly opened stream. Reuse the
                # synthesized WAV once, on this exact sink, never a fallback.
                # Do not repeat narration that has already played for a while.
                if attempt == 2 or not exc.retryable:
                    raise
                event('audio_retry', session_id=session_id, sink=sink, attempt=2,
                      error=str(exc), elapsed_seconds=round(exc.elapsed, 3))
                if not wait_for_speaker(sink, cancelled):
                    if cancelled():
                        return
                    raise
                if motion is not None:
                    motion.begin()


class PlaybackError(RuntimeError):
    def __init__(self, message, *, elapsed):
        super().__init__(message)
        self.elapsed = elapsed
        transient = ('Entity killed', 'Connection terminated', 'Connection refused',
                     'No such entity', 'Input/output error')
        self.retryable = elapsed <= 1.0 and any(reason in message for reason in transient)


def wait_for_speaker(sink, cancelled):
    """Wait briefly for the same USB sink; reset/shutdown cancels recovery."""
    ready_after = time.monotonic() + .5
    deadline = ready_after + 2.5
    while not cancelled():
        now = time.monotonic()
        if now >= deadline:
            return False
        if now >= ready_after:
            try:
                inventory = subprocess.check_output(
                    ['pactl', '--format=json', 'list', 'sinks'], text=True,
                    stderr=subprocess.DEVNULL, timeout=min(.5, deadline - now))
                sinks = json.loads(inventory)
                if isinstance(sinks, list) and any(
                        isinstance(item, dict) and item.get('name') == sink for item in sinks):
                    return not cancelled()
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        time.sleep(.05)
    return False


def _play_file(filename, arguments, duration, robot, cancelled, session_id, motion,
               *, sink, attempt):
    neutral_robot = robot
    if cancelled():
        return
    proc = subprocess.Popen([*arguments, filename],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    started = time.monotonic()
    event('audio_start', session_id=session_id, seconds=round(duration, 3),
          motion=robot is not None and motion is not None, antennas=robot is not None and motion is not None,
          attempt=attempt, sink=sink)
    moves = 0
    active_gesture = None
    try:
        while proc.poll() is None:
            if cancelled():
                proc.terminate()
                break
            elapsed = time.monotonic() - started
            if elapsed > duration + 8:
                proc.terminate()
                raise TimeoutError('Speaker playback timed out')
            if robot is not None and motion is not None:
                try:
                    head, antennas = motion.evaluate(elapsed)
                    robot.set_target(head=head, antennas=antennas)
                    if motion.active_name != active_gesture:
                        active_gesture = motion.active_name
                        event('speaking_gesture', session_id=session_id, name=active_gesture)
                    moves += 1
                except Exception as exc:
                    event('motion_error', error=str(exc))
                    robot = None
            time.sleep(.02)
        proc.wait(timeout=2)
        if not cancelled() and proc.returncode != 0:
            error = proc.stderr.read().decode(errors='replace').strip() or 'Speaker playback failed'
            raise PlaybackError(error, elapsed=time.monotonic() - started)
    finally:
        try:
            if proc.poll() is None:
                proc.kill(); proc.wait(timeout=2)
        finally:
            # A stuck audio process must not bypass the robot's return to rest.
            try:
                if neutral_robot is not None:
                    try:
                        from reachy_mini.utils import create_head_pose
                        neutral_robot.goto_target(head=create_head_pose(), antennas=list(REST_ANTENNAS), duration=.4, body_yaw=None)
                    except Exception as exc:
                        event('motion_error', error=str(exc))
                event('audio_end', session_id=session_id, cancelled=cancelled(), head_updates=moves,
                      elapsed_seconds=round(time.monotonic() - started, 3), exit_code=proc.returncode,
                      attempt=attempt, sink=sink)
            finally:
                proc.stderr.close()


def play_reply(samples, rate, robot, cancelled, session_id, motion=None, *, connection,
               cue='speaking'):
    """Read the output once; a UI change takes effect on the following reply."""
    if cancelled():
        return
    if not valid_cue(cue):
        raise ValueError('Unknown speech cue')
    if motion is not None:
        motion.set_cue(cue)
    event('playback_cue', session_id=session_id, cue=cue)
    output = selected_output()
    if output['kind'] == 'usb':
        # Passing the sink explicitly prevents PulseAudio's default or the Reachy
        # speaker from taking over if the selected USB output is unplugged.
        play(samples, rate, robot, cancelled, session_id, motion,
             sink=output['sink'], gainenabled=False)
    elif output['kind'] == 'reachy':
        if connection.mode == 'wireless':
            from speech.wireless import play_wireless
            play_wireless(samples, rate, robot, cancelled, session_id, motion,
                          connection=connection, emit=event)
        else:
            play(samples, rate, robot, cancelled, session_id, motion)
    else:
        raise OutputError('The selected audio output is invalid.')


class Commands:
    def __init__(self):
        self.jobs = queue.Queue(maxsize=8)
        self.session = None
        self.generation = 0
        self.stopping = False

    def accept(self, command):
        """Validate one internal command before changing the current adventure."""
        if not isinstance(command, dict):
            raise ValueError('Speech command must be an object')
        kind = command.get('cmd')
        if kind not in ('say', 'cancel', 'shutdown'):
            raise ValueError('Unknown speech command')
        session = command.get('session_id')
        if kind != 'shutdown' and (not isinstance(session, str) or not session or len(session) > 128):
            raise ValueError('Speech command needs a valid session')
        if kind == 'say':
            cue = command.get('cue', 'speaking')
            if not valid_cue(cue):
                raise ValueError('Unknown speech cue')
            text = command.get('text')
            if not isinstance(text, str) or not text.strip():
                raise ValueError('Speech text must be a nonempty string')
            text = guard_text(text, boundary='speech_worker').text
            if not self.stopping and session == self.session:
                try:
                    self.jobs.put_nowait((self.generation, session, text[:1500], cue))
                except queue.Full:
                    event('speech_error', error='Speech queue is full')
        elif not self.stopping:
            self.generation += 1
            self.session = session
            while True:
                try: self.jobs.get_nowait()
                except queue.Empty: break
            event('cancelled', session_id=self.session)
            if kind == 'shutdown':
                self.stopping = True

    def read(self):
        try:
            for line in sys.stdin:
                try:
                    self.accept(json.loads(line))
                    if self.stopping:
                        break
                except (ValueError, TypeError, AttributeError) as exc:
                    event('speech_error', error=str(exc))
        finally:
            self.stopping = True
            self.generation += 1


class TurnPause:
    """Leave one quiet second between replies, counting synthesis time."""
    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self.clock = clock
        self.sleep = sleep
        self.finished_turn = None

    def finished(self, generation):
        # Playback has finished and the robot has returned to neutral.
        self.finished_turn = (generation, self.clock())

    def wait(self, generation, cancelled):
        if self.finished_turn is None or self.finished_turn[0] != generation:
            return not cancelled()
        deadline = self.finished_turn[1] + DM_PAUSE_SECONDS
        while not cancelled():
            remaining = deadline - self.clock()
            if remaining <= 0:
                return True
            self.sleep(min(.05, remaining))
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default='/home/jetson/src/reachy-mini-jetson-assistant')
    parser.add_argument('--voice', default='bm_george')
    parser.add_argument('--speed', type=float, default=.92)
    parser.add_argument('--provider', choices=('cuda','cpu'), default='cuda')
    parser.add_argument('--no-motion', action='store_true')
    parser.add_argument('--sample', help='Synthesize one test line to this WAV, without speaker or motion')
    parser.add_argument('--isolation-report', help='Write process/library audit JSON (requires --sample)')
    args = parser.parse_args()
    if args.isolation_report and not args.sample:
        parser.error('--isolation-report requires --sample')
    kokoro = None
    robot = None
    raw_robot = None
    tracking = None
    safe_to_rest = True
    motion = None
    connection = None if args.sample else ReachyConnection.from_env()
    commands = Commands()
    turn_pause = TurnPause()
    if not args.sample:
        threading.Thread(target=commands.read, daemon=True, name='speech-commands').start()
    def stop_worker(signum, frame):
        commands.stopping = True
        commands.generation += 1
    signal.signal(signal.SIGTERM, stop_worker)
    signal.signal(signal.SIGINT, stop_worker)
    started = time.monotonic()
    try:
        if connection is not None and connection.mode == 'wireless':
            # Read-only checks before allocating the model or touching motors.
            from speech.wireless_control import check_sdk
            sdk_version = check_sdk()
            try:
                require_media = selection_id() == 'reachy'
            except OutputError as exc:
                # Preserve an invalid/unavailable selection for a clear error at
                # playback time; it must never silently select another speaker.
                event('audio_output_error', error=str(exc))
                require_media = False
            status = connection.request('GET', '/api/daemon/status')
            media = connection.request('GET', '/api/media/status') if require_media else None
            installed = read_wireless_install_source(connection, status)
            validate_wireless_daemon(status, media, installed,
                                     require_media=require_media, sdk_version=sdk_version)
        kokoro, actual = load_tts(Path(args.source), args.provider)
        if args.voice not in kokoro.voices:
            raise ValueError('Voice is not in the installed Kokoro voices')
        event('tts_ready', provider=actual, voice=args.voice, speed=args.speed,
              load_seconds=round(time.monotonic()-started,3))
        lang = 'en-gb' if args.voice.startswith('b') else 'en-us'
        if args.sample:
            import numpy as np
            started = time.monotonic()
            samples, rate = synthesize(kokoro, 'Welcome, adventurers. Beyond this gate, a goblin guards a stolen silver bell. Choose your path wisely.', args.voice, args.speed, lang)
            with wave.open(args.sample,'wb') as wav:
                wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(rate)
                wav.writeframes((np.clip(samples,-1,1)*32767).astype('<i2').tobytes())
            audit_tts(kokoro, args.isolation_report)
            event('sample_ready', file=args.sample, sample_rate=rate, audio_seconds=round(len(samples)/rate,3), synthesis_seconds=round(time.monotonic()-started,3))
            return
        if not args.no_motion and not commands.stopping:
            try:
                motion = SpeakingMotion()
                raw_robot = robot = connect_robot(connection)
                event('robot_ready')
                from speech.tracking_runtime import start_tracking
                tracking = start_tracking(raw_robot, connection, event)
                if tracking is not None:
                    robot = tracking.motion
            except TrackingShutdownError:
                safe_to_rest = False
                raise
            except Exception as exc:
                event('motion_error', error=str(exc))
        event('ready', voice=args.voice, motion=robot is not None, transport=connection.mode,
              face_tracking=tracking is not None,
              gestures=[name for name, _ in motion.moves] if motion is not None else [],
              missing_gestures=motion.unavailable if motion is not None else [])
        while not commands.stopping:
            try:
                generation, session_id, text, cue = commands.jobs.get(timeout=.1)
            except queue.Empty:
                continue
            cancelled = lambda: commands.stopping or commands.generation != generation
            if cancelled() or not text.strip():
                continue
            try:
                started = time.monotonic()
                samples, rate = synthesize(kokoro, text, args.voice, args.speed, lang, cancelled)
                if cancelled() or samples is None:
                    continue
                audit_tts(kokoro, cancelled=cancelled)
                event('synthesized', session_id=session_id, seconds=round(time.monotonic()-started,3),
                      characters=len(text), cue=cue)
                if not turn_pause.wait(generation, cancelled):
                    continue
                play_reply(samples, rate, robot, cancelled, session_id, motion,
                           connection=connection, cue=cue)
                if not cancelled():
                    turn_pause.finished(generation)
            except SpeechCancelled:
                continue
            except Exception as exc:
                event('speech_error', session_id=session_id, error=str(exc))
    except Exception as exc:
        event('speech_error', error=str(exc))
        raise
    finally:
        if kokoro is not None and callable(getattr(kokoro, 'close', None)):
            try:
                kokoro.close()
            except Exception as exc:
                event('speech_error', error='Speech cleanup failed: ' + str(exc))
        if tracking is not None:
            try:
                tracking.close()
            except TrackingShutdownError as exc:
                safe_to_rest = False
                event('motion_error', error=str(exc))
        robot = raw_robot
        if robot is not None:
            try:
                from reachy_mini.utils import create_head_pose
                if safe_to_rest:
                    robot.goto_target(head=create_head_pose(), antennas=list(REST_ANTENNAS), duration=.4, body_yaw=None)
            except Exception:
                pass
            if connection.mode == 'wireless':
                robot.close()
            else:
                robot.media_manager.close()
                robot.client.disconnect()


if __name__ == '__main__':
    main()
