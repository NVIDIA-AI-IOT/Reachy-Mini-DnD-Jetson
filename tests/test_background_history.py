# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Slow observer writes must not delay replies or reorder adventure close."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from hermes.narrator import ROOT
from hermes.session_history import BackgroundHistory, request_metadata


def event():
    now = time.time()
    return {'metadata': request_metadata({'session_id': 'one-adventure'}, 'narrate'),
            'input_text': '{"stage":"gate"}', 'output_text': 'The gate opens.',
            'end_reason': 'response_received', 'started_at': now - 2, 'finished_at': now}


class BackgroundHistoryTests(unittest.TestCase):
    def test_slow_storage_does_not_block_enqueue_and_close_stays_after_reply(self):
        writer = BackgroundHistory(Path('/unused/state.db'))
        started, release = threading.Event(), threading.Event()
        jobs = []
        def slow(job):
            jobs.append(job)
            if job[0] == 'record':
                started.set()
                release.wait(2)
        with patch.object(writer, '_apply', side_effect=slow):
            self.assertTrue(writer.record(event(), model='nemotron'))
            self.assertTrue(started.wait(1))
            self.assertTrue(writer.end('one-adventure', 'complete'))
            self.assertEqual(len(jobs), 1)  # Enqueue returned despite blocked storage.
            release.set()
            writer.close()
        self.assertEqual([job[0] for job in jobs], ['record', 'end'])

    def test_record_is_detached_from_caller_and_queue_is_bounded(self):
        writer = BackgroundHistory(Path('/unused/state.db'), capacity=1)
        started, release = threading.Event(), threading.Event()
        jobs = []
        def slow(job):
            jobs.append(job)
            if len(jobs) == 1:
                started.set()
                release.wait(2)
        with patch.object(writer, '_apply', side_effect=slow):
            first = event()
            self.assertTrue(writer.record(first, model='nemotron'))
            self.assertTrue(started.wait(1))
            first['output_text'] = 'changed'
            self.assertTrue(writer.end('one-adventure', 'complete'))
            with self.assertLogs('hermes.session_history', level='WARNING'):
                self.assertFalse(writer.record(event(), model='nemotron'))
            release.set()
            writer.close()
        self.assertEqual(jobs[0][1]['output_text'], 'The gate opens.')
        self.assertFalse(writer.end('one-adventure', 'reset'))

    def test_write_failure_does_not_stop_following_events(self):
        writer = BackgroundHistory(Path('/unused/state.db'))
        processed = threading.Event()
        calls = []
        def apply(job):
            calls.append(job)
            if len(calls) == 1:
                raise OSError('storage unavailable')
            processed.set()
        with patch.object(writer, '_apply', side_effect=apply), self.assertLogs('hermes.session_history', level='WARNING'):
            self.assertTrue(writer.record(event(), model='nemotron'))
            self.assertTrue(writer.end('one-adventure', 'reset'))
            self.assertTrue(processed.wait(1))
            writer.close()
        self.assertEqual(len(calls), 2)

    def test_invalid_or_oversized_records_never_start_writer(self):
        writer = BackgroundHistory(Path('/unused/state.db'))
        for bad in (None, {}, {**event(), 'output_text': 'x' * 33000},
                    {**event(), 'started_at': float('nan')},
                    {**event(), 'finished_at': 1}):
            self.assertFalse(writer.record(bad, model='nemotron'))
        self.assertIsNone(writer._thread)
        writer.close()

    def test_connections_and_original_event_times_are_owned_by_writer_thread(self):
        writer = BackgroundHistory(Path('/unused/state.db'))
        e = event()
        calls = []
        class History:
            def finish(self, output, reason, **kwargs):
                calls.append(('finish', threading.get_ident(), output, reason, kwargs))
        def start(*args, **kwargs):
            calls.append(('start', threading.get_ident(), args, kwargs))
            return History()
        with patch('hermes.session_history.RequestHistory.start', side_effect=start):
            writer.record(e, model='nemotron')
            writer.close()
        self.assertNotEqual(calls[0][1], threading.get_ident())
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertEqual(calls[0][3]['started_at'], e['started_at'])
        self.assertEqual(calls[1][4]['finished_at'], e['finished_at'])

    def test_shutdown_deadline_does_not_wait_forever_for_storage(self):
        writer = BackgroundHistory(Path('/unused/state.db'))
        started, release = threading.Event(), threading.Event()
        def apply(job):
            started.set()
            release.wait(2)
        with patch.object(writer, '_apply', side_effect=apply):
            writer.record(event(), model='nemotron')
            self.assertTrue(started.wait(1))
            with self.assertLogs('hermes.session_history', level='WARNING'):
                writer.close(timeout=0)
            self.assertTrue(writer._abort.is_set())
            release.set()
            writer._thread.join(1)
        self.assertFalse(writer._thread.is_alive())


class InstalledBackgroundHistoryTests(unittest.TestCase):
    def test_native_history_keeps_original_timestamps_and_final_adventure_status(self):
        installation = Path(os.environ.get('DND_HERMES_DIR', '/home/jetson/.hermes/hermes-agent'))
        python = Path(os.environ.get('DND_HERMES_PYTHON', str(installation / 'venv/bin/python')))
        if not python.is_file() or not (installation / 'hermes_state.py').is_file():
            self.skipTest('Installed Hermes required for native history integration.')
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            e = event()
            # A queued completed turn may be old when storage finally recovers.
            # Retention must not mark this current record interrupted before its reply.
            e['started_at'] -= 180
            e['finished_at'] -= 180
            code = """import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from hermes.session_history import BackgroundHistory
writer=BackgroundHistory(Path(sys.argv[2])/'state.db')
event=json.load(sys.stdin)
assert writer.record(event,model='test-model')
assert writer.end('one-adventure','complete')
writer.close(timeout=10)
assert not writer._thread.is_alive()
"""
            env = dict(os.environ, HERMES_HOME=str(runtime), HERMES_DISABLE_TELEMETRY='1')
            result = subprocess.run([str(python), '-c', code, str(installation), str(runtime)],
                                    input=json.dumps(e), text=True, capture_output=True, cwd=ROOT,
                                    env=env, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            with sqlite3.connect(runtime/'state.db') as db:
                times = db.execute('SELECT started_at,finished_at,end_reason FROM dnd_requests').fetchone()
                self.assertEqual(times, (e['started_at'], e['finished_at'], 'response_received'))
                messages = db.execute('SELECT role,timestamp FROM messages ORDER BY id').fetchall()
                self.assertEqual(messages, [('user', e['started_at']), ('assistant', e['finished_at'])])
                self.assertEqual(db.execute('SELECT message_count,end_reason FROM sessions').fetchone(), (2,'complete'))
