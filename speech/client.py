# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Send DM text to one warm Kokoro + Reachy playback process."""
import json
import logging
import os
from pathlib import Path
import queue
import subprocess
import threading

from speech.connection import ReachyConnection
from speech.cues import valid_cue
from guardrails.content import guard_text

ROOT = Path(__file__).resolve().parents[1]


class Speech:
    def __init__(self):
        connection = ReachyConnection.from_env()
        # Allow an in-flight upload and its bounded stop/file cleanup to finish.
        self._shutdown_timeout = 14 if connection.mode == 'wireless' else 4
        worker_env = dict(os.environ)
        if connection.mode == 'wireless':
            # websockets uses urllib proxy discovery; route only this robot
            # directly while preserving proxies for optional gesture downloads.
            bypass = worker_env.get('no_proxy', worker_env.get('NO_PROXY', ''))
            bypass = ','.join(filter(None, [bypass, connection.host]))
            worker_env['NO_PROXY'] = worker_env['no_proxy'] = bypass
        source = Path(os.environ.get('DND_REACHY_SOURCE', '/home/jetson/src/reachy-mini-jetson-assistant'))
        python = os.environ.get('DND_SPEECH_PYTHON', str(ROOT / '.venv-speech/bin/python'))
        self.voice = os.environ.get('DND_VOICE', 'bm_george')
        self._queue = queue.Queue(maxsize=8)
        self._lock = threading.Lock()
        self._closed = False
        self._failed = False
        self._session = None
        (ROOT / 'runtime').mkdir(exist_ok=True)
        self._log = (ROOT / 'runtime/speech.log').open('a', buffering=1)
        try:
            self._process = subprocess.Popen([
                python, '-u', '-m', 'speech.scripts.worker', '--source', str(source),
                '--voice', self.voice, '--speed', os.environ.get('DND_VOICE_SPEED', '.92'),
                '--provider', os.environ.get('DND_TTS_PROVIDER', 'cuda'),
            ], cwd=ROOT, env=worker_env, stdin=subprocess.PIPE, stdout=self._log, stderr=self._log, text=True, bufsize=1)
        except Exception:
            self._log.close()
            raise
        self._writer = threading.Thread(target=self._write, name='reachy-speech', daemon=True)
        self._writer_started = False
        try:
            self._writer.start()
            self._writer_started = True
        except Exception:
            self.close()
            raise

    def _write(self):
        while True:
            command = self._queue.get()
            if command is None:
                return
            try:
                self._process.stdin.write(json.dumps(command) + '\n')
                self._process.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                with self._lock:
                    self._fail()
                return

    def _discard_pending(self):
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def _fail(self):
        # Called with _lock held. A dead worker must not accumulate future turns.
        if not self._failed:
            self._failed = True
            self._discard_pending()
            self._queue.put_nowait(None)
            logging.error('Reachy speech worker stopped; see runtime/speech.log. '
                          'Restart the chat service to restore speech.')

    def _available(self):
        if self._closed or self._failed:
            return False
        if self._process.poll() is not None:
            self._fail()
            return False
        return True

    @property
    def available(self):
        with self._lock:
            return self._available()

    def health(self):
        with self._lock:
            available = self._available()
            error = None
            if self._failed:
                error = ('Reachy speech stopped. Restart the chat service to restore speech; '
                         'see runtime/speech.log.')
            elif self._closed:
                error = 'Reachy speech is closed.'
            return {'available': available, 'error': error}

    def say(self, session_id, text, *, cue='speaking'):
        if not valid_cue(cue):
            return False
        if not isinstance(session_id, str) or not session_id or len(session_id) > 128:
            return False
        if not isinstance(text, str) or not text.strip():
            return False
        text = guard_text(text, boundary='speech_client').text
        with self._lock:
            if not self._available() or session_id != self._session:
                return False
            try:
                command = {'cmd': 'say', 'session_id': session_id, 'text': text[:1500]}
                if cue != 'speaking':
                    command['cue'] = cue
                self._queue.put_nowait(command)
            except queue.Full:
                logging.warning('Reachy speech queue is full; skipping this spoken reply.')
                return False
        return True

    def cancel(self, session_id):
        if not isinstance(session_id, str) or not session_id or len(session_id) > 128:
            return False
        with self._lock:
            if not self._available():
                return False
            # Reset must take priority over unsent lines, even if the pipe is blocked.
            self._session = session_id
            self._discard_pending()
            self._queue.put_nowait({'cmd': 'cancel', 'session_id': session_id})
        return True

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._discard_pending()
            self._queue.put_nowait({'cmd': 'shutdown'})
            self._queue.put_nowait(None)
        try:
            try:
                self._process.wait(timeout=self._shutdown_timeout)
            except subprocess.TimeoutExpired:
                self._process.terminate()
                try:
                    self._process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            logging.exception('Reachy speech worker did not stop cleanly.')
        finally:
            if self._writer_started:
                self._writer.join(timeout=1)
            # Closing a TextIO pipe while another thread is blocked in write can
            # wait on its internal lock forever. Leave it to that daemon thread
            # only if even kill failed to release the pipe.
            if not self._writer_started or not self._writer.is_alive():
                self._process.stdin.close()
            else:
                logging.error('Reachy speech writer did not stop; skipped blocking pipe close.')
            self._log.close()
