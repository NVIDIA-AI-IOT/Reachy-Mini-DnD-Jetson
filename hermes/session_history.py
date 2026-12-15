# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""One observation-only native Hermes session per adventure.

Each model call retains its own request ID. Saved transcripts never become model
context; the parent can mark interrupted requests without importing Hermes.
"""
from __future__ import annotations

import json
import logging
import math
import queue
import threading
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
import uuid

MAX_SESSIONS = 500
MAX_REQUESTS = 200
MAX_AGE_SECONDS = 7 * 24 * 60 * 60
MAX_REPLY_CHARS = 8000
REQUEST_ID = re.compile(r"dnd-[0-9a-f]{32}\Z")
LOCATIONS = ("Gate", "Courtyard", "Bridge", "Rune chamber", "Treasure room")


def _label(value, limit):
    text = "".join(char for char in str(value or "")
                   if not unicodedata.category(char).startswith("C"))
    return " ".join(text.split())[:limit]


def adventure_session_id(adventure_id: str) -> str:
    return 'dnd-' + uuid.uuid5(uuid.NAMESPACE_URL, 'reachy-dnd:' + adventure_id).hex


def request_metadata(context: dict, task: str) -> dict:
    """Keep observation metadata separate from the bounded model payload."""
    request_id = 'dnd-' + uuid.uuid4().hex
    raw_adventure = context.get('session_id')
    # Missing IDs are isolated requests, never a shared anonymous adventure.
    adventure = raw_adventure if isinstance(raw_adventure, str) and 0 < len(raw_adventure) <= 128 else request_id
    session_id = adventure_session_id(adventure)
    stage = context.get('stage_index')
    actor = context.get('actor')
    return {'request_id': request_id, 'session_id': session_id,
            'title': f'Blackthorn Keep · {session_id[4:]}',
            'task': 'interpret' if task == 'interpret' else 'narrate',
            'actor': _label(actor.get('name') if isinstance(actor, dict) else None, 24) or 'Hero',
            'location': LOCATIONS[stage] if type(stage) is int and 0 <= stage < len(LOCATIONS) else 'Adventure',
            'adventure_id': adventure,
            'stage_index': stage if type(stage) is int else None,
            'revision': context.get('revision') if type(context.get('revision')) is int else None}


def _finish_request(connection, request_id, reason, *, finished_at=None):
    completed_at = time.time() if finished_at is None else finished_at
    row = connection.execute('SELECT session_id, user_message_id FROM dnd_requests '
                             'WHERE request_id=? AND finished_at IS NULL', (request_id,)).fetchone()
    if row is None:
        return
    # Native transcript appends commit independently. A worker can exit after
    # saving its reply but before updating our observation status; preserve that
    # recorded result instead of claiming that no reply was saved.
    reply = connection.execute('SELECT finish_reason FROM messages WHERE session_id=? '
                               "AND platform_message_id=? AND role='assistant' ORDER BY id DESC LIMIT 1",
                               (row[0], request_id + ':output')).fetchone()
    if reply is not None:
        connection.execute('UPDATE dnd_requests SET finished_at=?, end_reason=? WHERE request_id=?',
                           (completed_at, reply[0] or 'response_recorded', request_id))
        return
    connection.execute('UPDATE dnd_requests SET finished_at=?, end_reason=? WHERE request_id=?',
                       (completed_at, reason, request_id))
    # This is an observation status on the request, not an invented model reply.
    connection.execute('UPDATE messages SET content=content || ? WHERE id=? AND session_id=?',
                       (f'\n\n_Observer: request ended ({reason}); no completed model reply was recorded._',
                        row[1], row[0]))


def finish_interrupted(db_path: Path, request_id: str | None, reason: str) -> None:
    """Close only the failed request; keep the adventure available for later turns."""
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        return
    if reason not in {'timeout', 'worker_failed', 'worker_exited', 'interrupted'}:
        reason = 'interrupted'
    try:
        connection = sqlite3.connect(db_path.resolve().as_uri() + '?mode=rw', uri=True, timeout=.1)
        try:
            with connection:
                exists = connection.execute("SELECT 1 FROM sqlite_master WHERE name='dnd_requests'").fetchone()
                if exists:
                    _finish_request(connection, request_id, reason)
                else:  # Compatibility with an older worker's per-request history.
                    connection.execute("UPDATE sessions SET ended_at=?, end_reason=? "
                                       "WHERE id=? AND source='cli' AND ended_at IS NULL",
                                       (time.time(), reason, request_id))
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        pass


def end_adventure(db_path: Path, adventure_id: str, reason: str) -> None:
    if not isinstance(adventure_id, str) or not adventure_id or reason not in {'reset', 'complete'}:
        return
    try:
        connection = sqlite3.connect(db_path.resolve().as_uri() + '?mode=rw', uri=True, timeout=.1)
        try:
            with connection:
                connection.execute("UPDATE sessions SET ended_at=?, end_reason=? "
                                   "WHERE id=? AND source='cli' AND ended_at IS NULL",
                                   (time.time(), reason, adventure_session_id(adventure_id)))
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        pass


def _heading(metadata):
    # Plain headings avoid rendering player-supplied Markdown or HTML as markup.
    name = re.sub(r'[^\w .-]', '', str(metadata.get('actor', 'Hero')))[:24] or 'Hero'
    location = metadata.get('location') if metadata.get('location') in LOCATIONS else 'Adventure'
    task = 'interpret' if metadata.get('task') == 'interpret' else 'narrate'
    return f"{name} · {location} · {task} · request {metadata['request_id'][4:]}"


class RequestHistory:
    """Best-effort native history; storage faults never change the model response."""
    def __init__(self):
        self.db = None
        self.request_id = None
        self.session_id = None
        self.metadata = {}

    @classmethod
    def start(cls, runtime: Path, metadata: dict, model: str, message: str, *, started_at=None):
        history = cls()
        try:
            if not isinstance(metadata, dict) or not all(
                    REQUEST_ID.fullmatch(str(metadata.get(key, ''))) for key in ('request_id', 'session_id')):
                return history
            from hermes_state import SessionDB

            class ObserverDB(SessionDB):
                _WRITE_PATIENCE_S = .1
                _TRANSCRIPT_WRITE_PATIENCE_S = .1

            db_path = runtime / 'state.db'
            history.db = ObserverDB(db_path=db_path)
            history.db._conn.execute('PRAGMA busy_timeout=100')
            history.db._conn.execute('''CREATE TABLE IF NOT EXISTS dnd_requests (
                request_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                user_message_id INTEGER, started_at REAL NOT NULL, finished_at REAL, end_reason TEXT,
                metadata TEXT NOT NULL)''')
            history.db._conn.execute('CREATE INDEX IF NOT EXISTS dnd_requests_session ON dnd_requests(session_id, started_at)')
            history.request_id, history.session_id = metadata['request_id'], metadata['session_id']
            history.metadata = metadata
            history.db.create_session(history.session_id, 'cli', model=_label(model, 120),
                                      model_config={'dnd_observer': True, 'history_version': 2,
                                                    'adventure_id': metadata.get('adventure_id')})
            history.db.set_auto_title_if_empty(history.session_id, _label(metadata.get('title'), 100))
            # A repeated start for the same request must not duplicate its input.
            if history.db._conn.execute('SELECT 1 FROM dnd_requests WHERE request_id=?',
                                        (history.request_id,)).fetchone():
                history.db.close()
                history.db = None
                return history
            details = {key: metadata.get(key) for key in ('request_id', 'task', 'actor', 'location',
                       'stage_index', 'revision', 'loaded_skills')}
            # json fences are deliberately longer than any run of ticks in the input.
            fence = '`' * max(3, 1 + max((len(run) for run in re.findall(r'`+', message)), default=0))
            content = f'{_heading(metadata)}\n\n{fence}json\n{message}\n{fence}'
            user_id = history.db.append_message(history.session_id, 'user', content,
                                                api_content=message, display_metadata={'dnd_request': details},
                                                platform_message_id=history.request_id + ':input', timestamp=started_at)
            history.db._conn.execute('INSERT INTO dnd_requests VALUES (?, ?, ?, ?, NULL, NULL, ?)',
                                    (history.request_id, history.session_id, user_id,
                                     time.time() if started_at is None else started_at, json.dumps(details)))
            history._prune()
            db_path.chmod(0o600)
        except Exception:
            history.finish('', 'history_unavailable')
        return history

    def _prune(self):
        connection = self.db._conn
        rows = connection.execute("SELECT s.id, COALESCE(MAX(m.timestamp),s.started_at) AS activity "
            "FROM sessions s LEFT JOIN messages m ON m.session_id=s.id "
            "WHERE s.source='cli' AND s.id GLOB 'dnd-*' GROUP BY s.id ORDER BY activity DESC,s.id DESC").fetchall()
        cutoff = time.time() - MAX_AGE_SECONDS
        ids = [row[0] for index, row in enumerate(rows) if row[0] != self.session_id
               and REQUEST_ID.fullmatch(row[0]) and (index >= MAX_SESSIONS or row[1] < cutoff)]
        if ids:
            self.db.delete_sessions(ids)
        # Repair request status, never expire a whole adventure because it lasts >2 min.
        for row in connection.execute('SELECT request_id FROM dnd_requests WHERE finished_at IS NULL '
                                      'AND started_at < ? AND request_id != ?',
                                      (time.time() - 120, self.request_id)).fetchall():
            with connection:
                _finish_request(connection, row[0], 'interrupted')
        # Keep the most recent 200 request/reply pairs per adventure. FTS triggers
        # maintain their own indexes; counters are recomputed after deletion.
        expired = connection.execute('SELECT request_id FROM dnd_requests WHERE session_id=? '
                                     'AND finished_at IS NOT NULL ORDER BY started_at DESC,request_id DESC LIMIT -1 OFFSET ?',
                                     (self.session_id, MAX_REQUESTS - 1)).fetchall()
        for row in expired:
            with connection:
                connection.execute('DELETE FROM messages WHERE session_id=? AND platform_message_id IN (?,?)',
                                   (self.session_id, row[0] + ':input', row[0] + ':output'))
                connection.execute('DELETE FROM dnd_requests WHERE request_id=?', (row[0],))
        if expired:
            connection.execute('UPDATE sessions SET message_count=(SELECT COUNT(*) FROM messages WHERE session_id=?) WHERE id=?',
                               (self.session_id, self.session_id))

    def finish(self, raw_response: str, reason: str, *, finished_at=None) -> None:
        db, self.db = self.db, None
        if db is None:
            return
        try:
            row = db._conn.execute('SELECT finished_at FROM dnd_requests WHERE request_id=?', (self.request_id,)).fetchone()
            if row is None or row[0] is not None:
                return
            if raw_response:
                reply = raw_response[:MAX_REPLY_CHARS]
                if len(raw_response) > MAX_REPLY_CHARS:
                    reply += '\n[Response truncated in observer history.]'
                db.append_message(self.session_id, 'assistant', reply, finish_reason=reason,
                                  platform_message_id=self.request_id + ':output',
                                  display_metadata={'dnd_request_id': self.request_id, 'end_reason': reason},
                                  timestamp=finished_at)
                db._conn.execute('UPDATE dnd_requests SET finished_at=?,end_reason=? WHERE request_id=?',
                                 (time.time() if finished_at is None else finished_at, reason, self.request_id))
            else:
                with db._conn:
                    _finish_request(db._conn, self.request_id, reason, finished_at=finished_at)
        except Exception:
            pass
        finally:
            try:
                db.close()
            except Exception:
                pass


class BackgroundHistory:
    """Serialize best-effort history in the warm worker, away from model replies.

    The caller has already produced the response. FIFO ordering keeps a final
    response ahead of the adventure close, even when a database write is slow.
    This thread owns all of its SQLite connections; no connection crosses threads.
    """
    def __init__(self, db_path: Path, *, capacity=64):
        self.db_path = Path(db_path)
        self._jobs = queue.Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._closed = False
        self._abort = threading.Event()
        self._thread = None

    def _enqueue(self, item):
        with self._lock:
            if self._closed:
                return False
            try:
                self._jobs.put_nowait(item)
            except queue.Full:
                logging.getLogger(__name__).warning('Hermes history queue is full; response remains available.')
                return False
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name='hermes-history', daemon=True)
                self._thread.start()
        return True

    def record(self, event, *, model):
        # A detached, bounded record prevents caller mutation and unbounded
        # observational memory use while a slow storage operation is pending.
        if not isinstance(event, dict) or not isinstance(model, str):
            return False
        try:
            encoded = json.dumps(event, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode('utf-8')) > 32768:
                return False
            event = json.loads(encoded)
            metadata = event['metadata']
            if not isinstance(metadata, dict) or not all(
                    REQUEST_ID.fullmatch(str(metadata.get(k, ''))) for k in ('request_id', 'session_id')):
                return False
            if not all(isinstance(event.get(k), str) for k in ('input_text', 'output_text', 'end_reason')):
                return False
            for key in ('started_at', 'finished_at'):
                value = event.get(key)
                if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                    return False
            if event['finished_at'] < event['started_at']:
                return False
        except (KeyError, TypeError, ValueError, OverflowError):
            return False
        return self._enqueue(('record', event, model[:120]))

    def end(self, adventure_id, reason):
        if not isinstance(adventure_id, str) or not adventure_id or len(adventure_id) > 128:
            return False
        if reason not in ('complete', 'reset'):
            return False
        return self._enqueue(('end', adventure_id, reason))

    def _apply(self, job):
        if job[0] == 'end':
            end_adventure(self.db_path, job[1], job[2])
            return
        _, event, model = job
        history = RequestHistory.start(self.db_path.parent, event['metadata'], model,
                                       event['input_text'], started_at=event['started_at'])
        history.finish(event['output_text'], event['end_reason'], finished_at=event['finished_at'])

    def _run(self):
        while not self._abort.is_set():
            try:
                job = self._jobs.get(timeout=.05)
            except queue.Empty:
                with self._lock:
                    if self._closed:
                        return
                continue
            try:
                self._apply(job)
            except Exception:
                # No prompt, credentials, or response content enters logs.
                logging.getLogger(__name__).warning('Hermes history write failed; response remains available.')
            finally:
                self._jobs.task_done()

    def close(self, timeout=5.0):
        """Drain on shutdown only, with a deadline even if storage is stuck."""
        with self._lock:
            if self._closed and self._abort.is_set():
                return
            self._closed = True
            thread = self._thread
        if thread is not None:
            thread.join(timeout=max(0.0, timeout))
            if thread.is_alive():
                self._abort.set()
                logging.getLogger(__name__).warning('Hermes history shutdown deadline exceeded.')
