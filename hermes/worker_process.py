# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bounded, serial JSON transport for one warm Hermes subprocess."""
from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import threading
import time
import uuid

MAX_MESSAGE_BYTES = 65536


class WorkerProtocolError(ValueError):
    pass


class WarmWorker:
    """Reuse imports, never a model conversation; the caller serializes requests."""
    def __init__(self, command, *, cwd, env):
        self.command, self.cwd, self.env = command, cwd, env
        self.process = None
        self._buffer = bytearray()
        self._lifecycle = threading.Lock()
        self._closed = False
        self.ready = False

    def _remaining(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired('Hermes worker', 0)
        return remaining

    def _read(self, process, deadline):
        while True:
            if b'\n' in self._buffer:
                line, _, extra = self._buffer.partition(b'\n')
                self._buffer.clear()
                if extra:
                    raise WorkerProtocolError('Unexpected extra worker response')
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError) as exc:
                    raise WorkerProtocolError('Malformed worker response JSON') from exc
                if not isinstance(value, dict):
                    raise WorkerProtocolError('Worker response must be an object')
                return value
            if len(self._buffer) >= MAX_MESSAGE_BYTES:
                raise WorkerProtocolError('Worker response exceeded the size limit')
            readable, _, _ = select.select([process.stdout], [], [], self._remaining(deadline))
            if not readable:
                raise subprocess.TimeoutExpired('Hermes worker', 0)
            chunk = os.read(process.stdout.fileno(), min(4096, MAX_MESSAGE_BYTES - len(self._buffer)))
            if not chunk:
                raise WorkerProtocolError('Hermes worker stopped before completing its response')
            self._buffer.extend(chunk)

    def _write(self, process, value, deadline):
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode() + b'\n'
        if len(encoded) > MAX_MESSAGE_BYTES:
            raise WorkerProtocolError('Worker request exceeded the size limit')
        pending = memoryview(encoded)
        while pending:
            _, writable, _ = select.select([], [process.stdin], [], self._remaining(deadline))
            if not writable:
                raise subprocess.TimeoutExpired('Hermes worker', 0)
            try:
                written = os.write(process.stdin.fileno(), pending[:4096])
            except BlockingIOError:
                continue
            if not written:
                raise WorkerProtocolError('Hermes worker input closed')
            pending = pending[written:]

    def start(self):
        """Spawn without waiting; imports run before the first real request."""
        with self._lifecycle:
            if self._closed:
                raise WorkerProtocolError('Hermes worker is closed')
            if self.process is not None and self.process.poll() is None:
                return
        self.stop()
        with self._lifecycle:
            if self._closed:
                raise WorkerProtocolError('Hermes worker is closed')
            process = subprocess.Popen(self.command, cwd=self.cwd, env=self.env,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True)
            self.process = process
            self.ready = False
            self._buffer.clear()
            os.set_blocking(process.stdin.fileno(), False)

    def poll_ready(self):
        """Consume a completed startup handshake without waiting or starting work."""
        process = self.process
        if process is None or process.poll() is not None:
            return False
        if self.ready:
            return True
        try:
            if select.select([process.stdout], [], [], 0)[0]:
                chunk = os.read(process.stdout.fileno(), 4096)
                if not chunk:
                    raise WorkerProtocolError('Hermes worker stopped during startup')
                self._buffer.extend(chunk)
            if len(self._buffer) > MAX_MESSAGE_BYTES:
                raise WorkerProtocolError('Worker startup response exceeded the size limit')
            if b'\n' not in self._buffer:
                return False
            if self._read(process, time.monotonic() + .01) != {'ready': 1}:
                raise WorkerProtocolError('Hermes worker did not become ready')
            self.ready = True
            return True
        except Exception:
            self.stop()
            raise

    def warmup(self, deadline):
        self.start()
        if self.ready:
            return
        try:
            if self._read(self.process, deadline) != {'ready': 1}:
                raise WorkerProtocolError('Hermes worker did not become ready')
            self.ready = True
        except Exception:
            self.stop()
            raise

    def _exchange(self, request, deadline):
        try:
            self.warmup(deadline)
            process = self.process
            self._write(process, request, deadline)
            response = self._read(process, deadline)
            if (set(response) != {'id', 'result', 'timings'}
                    or response['id'] != request['id'] or not isinstance(response['result'], dict)
                    or not isinstance(response['timings'], dict)):
                raise WorkerProtocolError('Hermes worker response did not match this request')
            return response
        except Exception:
            # No automatic replay: a failed connection may have completed inference.
            self.stop()
            raise

    def request(self, payload, metadata, deadline):
        return self._exchange({'id': metadata['request_id'], 'payload': payload, 'metadata': metadata}, deadline)

    def prefill(self, payload, deadline):
        response = self._exchange({'id': uuid.uuid4().hex, 'command': 'prefill', 'payload': payload}, deadline)
        if response['result'] != {'prefilled': True}:
            raise WorkerProtocolError('Hermes prompt preparation did not complete')
        return response

    def control(self, command, fields, deadline):
        response = self._exchange({'id': uuid.uuid4().hex, 'command': command, **fields}, deadline)
        if response['result'] != {'ack': True}:
            self.stop()
            raise WorkerProtocolError('Hermes control was not acknowledged')

    def close(self, deadline):
        try:
            if self.process is not None and self.process.poll() is None:
                self.control('shutdown', {}, deadline)
                self.process.wait(timeout=self._remaining(deadline))
        finally:
            self.stop(close=True)

    def stop(self, *, close=False):
        with self._lifecycle:
            if close:
                self._closed = True
            process, self.process = self.process, None
            self.ready = False
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait(timeout=2)
        finally:
            for pipe in (process.stdin, process.stdout):
                if pipe is not None and not pipe.closed:
                    pipe.close()
