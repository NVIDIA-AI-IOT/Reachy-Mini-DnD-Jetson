# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bounded JSON pipe client; this module never imports pronunciation libraries."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import threading
import time

MAX_MESSAGE_BYTES = 16384
MAX_TEXT_CHARACTERS = 512


class SpeechCancelled(Exception):
    """An obsolete utterance must not reach synthesis or playback."""


def default_python(speech_python=None):
    # Do not resolve the symlink: a venv's python points at the base interpreter.
    venv = Path(speech_python or sys.executable).absolute().parent.parent
    return str(venv.with_name(venv.name + '-phonemizer') / 'bin/python')


def cpu_environment():
    # No inherited PYTHONPATH, LD_PRELOAD, LD_LIBRARY_PATH, user site or CUDA paths.
    return {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
            'CUDA_VISIBLE_DEVICES': '', 'NVIDIA_VISIBLE_DEVICES': 'void', 'OMP_NUM_THREADS': '1'}


class PhonemizerProcess:
    def __init__(self, python=None, *, timeout=10.0):
        self.python = python or os.environ.get('DND_PHONEMIZER_PYTHON') or default_python()
        self.timeout = timeout
        self._process = None
        self._buffer = b''
        self._serial = 0
        self._lock = threading.Lock()
        self.startup_report = None

    def _check(self, deadline, cancelled):
        if cancelled():
            raise SpeechCancelled('Speech was cancelled during phonemization')
        if time.monotonic() >= deadline:
            raise TimeoutError('CPU phonemizer timed out')

    def _read(self, deadline, cancelled):
        while b'\n' not in self._buffer:
            self._check(deadline, cancelled)
            if select.select([self._process.stdout], [], [], .05)[0]:
                data = os.read(self._process.stdout.fileno(), 4096)
                if not data:
                    raise RuntimeError('CPU phonemizer closed its output')
                self._buffer += data
                if len(self._buffer) > MAX_MESSAGE_BYTES:
                    raise RuntimeError('CPU phonemizer response exceeds the protocol limit')
        line, self._buffer = self._buffer.split(b'\n', 1)
        result = json.loads(line)
        if not isinstance(result, dict):
            raise RuntimeError('Invalid CPU phonemizer response')
        return result

    def _start(self, cancelled):
        if self._process is not None:
            return
        if cancelled():
            raise SpeechCancelled('Speech was cancelled before phonemization')
        helper = Path(__file__).with_name('scripts') / 'phonemize.py'
        self._buffer = b''
        self._process = subprocess.Popen(
            [self.python, '-I', '-u', str(helper)], env=cpu_environment(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        os.set_blocking(self._process.stdin.fileno(), False)
        ready = self._read(time.monotonic() + self.timeout, cancelled)
        if ready.get('event') != 'ready' or not isinstance(ready.get('audit'), dict):
            raise RuntimeError('CPU phonemizer failed initialization: ' + str(ready.get('error', 'bad protocol')))
        self.startup_report = ready['audit']

    def _request(self, operation, cancelled, **data):
        with self._lock:
            try:
                self._start(cancelled)
                self._serial += 1
                request = json.dumps({'id': self._serial, 'op': operation, **data}, ensure_ascii=False).encode() + b'\n'
                if len(request) > MAX_MESSAGE_BYTES:
                    raise ValueError('Phonemization request exceeds protocol limit')
                deadline = time.monotonic() + self.timeout
                while request:
                    self._check(deadline, cancelled)
                    if select.select([], [self._process.stdin], [], .05)[1]:
                        request = request[os.write(self._process.stdin.fileno(), request):]
                result = self._read(deadline, cancelled)
                self._check(deadline, cancelled)
                if result.get('id') != self._serial:
                    raise RuntimeError('CPU phonemizer response ID mismatch')
                if 'error' in result:
                    raise RuntimeError('CPU phonemizer: ' + str(result['error'])[:240])
                return result
            except BaseException:
                # No stale response can contaminate the next utterance. Reap even
                # on cancellation, malformed output, a crash or shutdown.
                self._close()
                raise

    def phonemize(self, text, lang, *, cancelled=lambda: False):
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARACTERS:
            raise ValueError('Phonemizer accepts 1–512 text characters')
        if not isinstance(lang, str) or not lang or len(lang) > 32:
            raise ValueError('Invalid phonemizer language')
        result = self._request('phonemize', cancelled, text=text, lang=lang)
        phonemes = result.get('phonemes')
        if not isinstance(phonemes, str) or len(phonemes) > 4096:
            self.close()
            raise RuntimeError('Invalid phoneme response')
        return phonemes

    def audit(self, *, cancelled=lambda: False):
        return self._request('audit', cancelled)['audit']

    def start(self):
        return self.audit()

    def _close(self):
        process, self._process = self._process, None
        self._buffer = b''
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1)
            else:
                process.wait()
        finally:
            process.stdin.close()
            process.stdout.close()

    def close(self):
        with self._lock:
            self._close()
