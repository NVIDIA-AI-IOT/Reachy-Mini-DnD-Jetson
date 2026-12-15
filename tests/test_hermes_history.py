# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Observer history stays truthful, bounded and outside gameplay state."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import Mock, patch

from hermes import HermesNarrator
from hermes.narrator import ROOT
from hermes.session_history import RequestHistory, finish_interrupted, request_metadata


class HistoryTests(unittest.TestCase):
    def test_metadata_is_allowlisted_bounded_and_unique(self):
        context = {'session_id': 'adventure-123', 'stage_index': 1, 'revision': 9,
                   'actor': {'name': 'Adi\u202e\n' + 'a' * 300},
                   'hidden_secret': 'never copied', 'api_key': 'never copied'}
        first = request_metadata(context, 'interpret')
        second = request_metadata(context, 'interpret')
        self.assertNotEqual(first['request_id'], second['request_id'])
        self.assertRegex(first['request_id'], r'^dnd-[0-9a-f]{32}$')
        self.assertLessEqual(len(first['title']), 100)
        self.assertEqual(first['session_id'], second['session_id'])
        self.assertEqual(first['title'], second['title'])
        self.assertEqual(first['location'], 'Courtyard')
        self.assertEqual(first['task'], 'interpret')
        self.assertEqual(first['revision'], 9)
        self.assertNotIn('never copied', json.dumps(first))
        self.assertNotIn('\u202e', first['title'])

    def test_full_adventure_id_prevents_prefix_collisions_and_missing_ids_do_not_merge(self):
        one = request_metadata({'session_id': 'same-prefix-aaaaaaaa'}, 'interpret')
        two = request_metadata({'session_id': 'same-prefix-bbbbbbbb'}, 'interpret')
        self.assertNotEqual(one['session_id'], two['session_id'])
        self.assertNotEqual(request_metadata({}, 'interpret')['session_id'],
                            request_metadata({}, 'interpret')['session_id'])

    def test_parent_closes_only_its_unfinished_request(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.db'
            identifiers = ['dnd-' + character * 32 for character in 'abc']
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE sessions (id TEXT, source TEXT, ended_at REAL, end_reason TEXT)')
                db.executemany('INSERT INTO sessions VALUES (?, ?, ?, ?)',
                               [(identifiers[0], 'cli', None, None),
                                (identifiers[1], 'cli', 1.0, 'response_received'),
                                (identifiers[2], 'telegram', None, None)])
            for identifier in identifiers:
                finish_interrupted(path, identifier, 'timeout')
            with sqlite3.connect(path) as db:
                rows = db.execute('SELECT ended_at, end_reason FROM sessions ORDER BY id').fetchall()
            self.assertIsNotNone(rows[0][0])
            self.assertEqual(rows[0][1], 'timeout')
            self.assertEqual(rows[1], (1.0, 'response_received'))
            self.assertEqual(rows[2], (None, None))

    def test_interruption_adopts_already_saved_reply_without_false_note_or_duplicate(self):
        # Simulate a worker exiting between the native assistant append and its
        # independent request-status update. Parent repair must trust the reply.
        for recorded_reason in ('response_received', 'response_failed', None):
            with self.subTest(recorded_reason=recorded_reason), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'state.db'
                request_id, session_id = 'dnd-' + 'a' * 32, 'dnd-' + 'b' * 32
                with sqlite3.connect(path) as db:
                    db.execute('CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, ended_at REAL)')
                    db.execute('CREATE TABLE dnd_requests (request_id TEXT PRIMARY KEY, session_id TEXT, '
                               'user_message_id INTEGER, finished_at REAL, end_reason TEXT)')
                    db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, '
                               'content TEXT, platform_message_id TEXT, finish_reason TEXT)')
                    db.execute("INSERT INTO sessions VALUES (?, 'cli', NULL)", (session_id,))
                    db.execute('INSERT INTO dnd_requests VALUES (?, ?, 1, NULL, NULL)',
                               (request_id, session_id))
                    db.execute("INSERT INTO messages VALUES (1, ?, 'user', ?, ?, NULL)",
                               (session_id, 'Original model input', request_id + ':input'))
                    db.execute("INSERT INTO messages VALUES (2, ?, 'assistant', ?, ?, ?)",
                               (session_id, 'Already saved model reply', request_id + ':output', recorded_reason))
                finish_interrupted(path, request_id, 'timeout')
                finish_interrupted(path, request_id, 'worker_exited')
                with sqlite3.connect(path) as db:
                    request = db.execute('SELECT finished_at, end_reason FROM dnd_requests').fetchone()
                    self.assertIsNotNone(request[0])
                    self.assertEqual(request[1], recorded_reason or 'response_recorded')
                    self.assertEqual(db.execute('SELECT content FROM messages ORDER BY id').fetchall(),
                                     [('Original model input',), ('Already saved model reply',)])
                    self.assertIsNone(db.execute('SELECT ended_at FROM sessions').fetchone()[0])

    def test_missing_history_does_not_create_a_database_or_break_a_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            finish_interrupted(runtime / 'state.db', 'dnd-' + 'a' * 32, 'timeout')
            self.assertFalse((runtime / 'state.db').exists())
            with patch.dict('sys.modules', {'hermes_state': None}):
                history = RequestHistory.start(runtime, request_metadata({}, 'interpret'), 'nemotron', '{}')
            history.finish('A normal reply.', 'response_received')
            self.assertFalse((runtime / 'state.db').exists())

    def test_observation_metadata_never_enters_model_payload(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'DND_NARRATOR': 'hermes', 'DND_MODEL_URL': 'http://127.0.0.1:8081/v1'}):
            narrator = HermesNarrator()
            narrator.diagnostics_path = Path(directory) / 'diagnostics.jsonl'
            narrator.history_path = Path(directory) / 'history/state.db'
            context = {'session_id': 'adventure-abc', 'revision': 4, 'stage_index': 0,
                       'actor': {'name': 'Adi'}, 'message': 'What is the capital of France?',
                       'hidden_secret': 'never visible', 'api_key': 'private'}
            with patch.object(narrator, 'health', return_value={'available': True}), \
                    patch.object(narrator, '_exchange', return_value={
                        'decision': {'kind': 'reply', 'text': 'Paris.'}}) as exchange:
                result = narrator.interpret(context)
            self.assertEqual(result['text'], 'Paris.')
            payload = exchange.call_args.args[0]
            for key in ('session_id', 'revision', 'hidden_secret', 'api_key', 'request_id'):
                self.assertNotIn(key, payload)
            metadata = exchange.call_args.args[1]
            self.assertEqual(metadata['adventure_id'], 'adventure-abc')
            self.assertEqual(metadata['revision'], 4)
            self.assertEqual(narrator._worker_environment()['HERMES_HOME'], str(narrator.history_path.parent))


class InstalledHermesHistoryTests(unittest.TestCase):
    def test_worker_writes_native_history_and_retention_without_a_model(self):
        installation = Path(os.environ.get('DND_HERMES_DIR', '/home/jetson/.hermes/hermes-agent'))
        python = Path(os.environ.get('DND_HERMES_PYTHON', str(installation / 'venv/bin/python')))
        if not python.is_file() or not (installation / 'hermes_state.py').is_file():
            self.skipTest('Installed Hermes is needed for the native schema integration test.')
        with tempfile.TemporaryDirectory(prefix='dnd-history-contract-') as directory:
            runtime = Path(directory) / 'game-profile'
            metadata = request_metadata({'actor': {'name': 'Adi'}, 'session_id': 'adventure123',
                                         'stage_index': 0, 'revision': 2}, 'interpret')
            payload = {'task': 'interpret', 'message': 'What is an LLM?',
                       'actor': {'name': 'Adi'}, 'visible_secret': None}
            bootstrap = textwrap.dedent('''\
                import json, runpy, sys, types
                stub = types.ModuleType('run_agent')
                class AIAgent:
                    def __init__(self, **kwargs):
                        assert kwargs['enabled_toolsets'] == []
                        assert kwargs['reasoning_config']['enabled'] is False
                        self.tools = []
                    def run_conversation(self, message, system_message):
                        assert self._persist_disabled is True
                        data = json.loads(message)
                        assert 'task' not in data and 'session_id' not in data
                        assert data['message'] == 'What is an LLM?'
                        return {'completed': True, 'final_response': json.dumps({'kind':'reply','text':'A language model generates text.','label':'','skill':'','difficulty':'','goal':''})}
                    def close(self):
                        pass
                stub.AIAgent = AIAgent
                sys.modules['run_agent'] = stub
                runpy.run_module('hermes.scripts.worker', run_name='__main__')
            ''')
            environment = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG') if key in os.environ}
            environment.update({'DND_HERMES_DIR': str(installation), 'HERMES_HOME': str(runtime),
                                'DND_MODEL_URL': 'http://127.0.0.1:1/v1', 'DND_MODEL_NAME': 'test-model',
                                'DND_HERMES_HISTORY_META': json.dumps(metadata),
                                'HERMES_DISABLE_TELEMETRY': '1', 'PYTHONDONTWRITEBYTECODE': '1'})
            result = subprocess.run([str(python), '-c', bootstrap], input=json.dumps(payload),
                                    cwd=ROOT, env=environment, text=True, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['decision']['text'], 'A language model generates text.')
            self.assertEqual(result.stderr, '')
            with sqlite3.connect(runtime / 'state.db') as db:
                db.row_factory = sqlite3.Row
                session = dict(db.execute('SELECT * FROM sessions').fetchone())
                messages = db.execute('SELECT role, content, api_content, display_metadata FROM messages ORDER BY id').fetchall()
            self.assertEqual(session['id'], metadata['session_id'])
            self.assertEqual(session['source'], 'cli')
            self.assertEqual(session['model'], 'test-model')
            manifest = json.loads(messages[0]['display_metadata'])['dnd_request']['loaded_skills']
            self.assertEqual([item['name'] for item in manifest],
                             ['dnd-respectful-play', 'dnd-conversation', 'dnd-action-rules', 'reachy-capabilities'])
            self.assertTrue(all(len(item['sha256']) == 64 for item in manifest))
            self.assertIsNone(session['end_reason'])
            self.assertIsNone(session['ended_at'])
            self.assertIsNone(session['system_prompt'])
            self.assertIsNone(session['system_prompt_hash'])
            self.assertEqual(session['message_count'], 2)
            self.assertEqual(session['tool_call_count'], 0)
            self.assertEqual([row['role'] for row in messages], ['user', 'assistant'])
            self.assertEqual(json.loads(messages[0]['api_content']), {k: v for k, v in payload.items() if k != 'task'})
            self.assertIn(metadata['request_id'][4:], messages[0]['content'])
            self.assertIn('Adi · Gate · interpret', messages[0]['content'])
            self.assertEqual(json.loads(messages[1]['content']), json.loads(result.stdout)['decision'])
            self.assertEqual((runtime / 'state.db').stat().st_mode & 0o777, 0o600)
            # Exercise the real native deletion hooks, including their message
            # indexes. A foreign session must never be pruned by the observer.
            pruning = textwrap.dedent('''\
                import os, sys, time
                from pathlib import Path
                sys.path.insert(0, os.environ['DND_HERMES_DIR'])
                from hermes_state import SessionDB
                import hermes.session_history as history
                runtime = Path(os.environ['HERMES_HOME'])
                history.MAX_SESSIONS = 3
                db = SessionDB(db_path=runtime / 'state.db')
                db.create_session('personal-session', 'cli')
                db.append_message('personal-session', 'user', 'Outside observer scope')
                old = 'dnd-' + 'f' * 32
                db.create_session(old, 'cli')
                db._conn.execute('UPDATE sessions SET started_at=? WHERE id=?', (time.time()-history.MAX_AGE_SECONDS-1, old))
                db.close()
                for _ in range(5):
                    meta = history.request_metadata({'actor': {'name':'Adi'}}, 'narrate')
                    row = history.RequestHistory.start(runtime, meta, 'test-model', '{}')
                    assert row.db is not None
                    row.finish('Adi attempts the gate.', 'response_received')
                db = SessionDB(db_path=runtime / 'state.db')
                rows = db._conn.execute('SELECT id FROM sessions').fetchall()
                assert len(rows) == 4, rows
                assert any(row[0] == 'personal-session' for row in rows)
                assert not any(row[0] == old for row in rows)
                assert db._conn.execute('SELECT COUNT(*) FROM messages').fetchone()[0] == 7
                db.close()
            ''')
            result = subprocess.run([str(python), '-c', pruning], cwd=ROOT, env=environment,
                                    text=True, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)


    def test_adventure_groups_five_heroes_and_keeps_request_failures_and_retention_separate(self):
        installation = Path(os.environ.get('DND_HERMES_DIR', '/home/jetson/.hermes/hermes-agent'))
        python = Path(os.environ.get('DND_HERMES_PYTHON', str(installation / 'venv/bin/python')))
        if not python.is_file() or not (installation / 'hermes_state.py').is_file():
            self.skipTest('Installed Hermes is needed for the native schema integration test.')
        with tempfile.TemporaryDirectory(prefix='dnd-history-grouped-') as directory:
            program = r'''import sys, time, json
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hermes_state import SessionDB
import hermes.session_history as h
runtime = Path(sys.argv[2])
def start(game, actor='Adi', task='interpret'):
    meta = h.request_metadata({'session_id':game, 'actor':{'name':actor},'stage_index':0}, task)
    row = h.RequestHistory.start(runtime, meta, 'test-model', '{"message":"What next?"}')
    assert row.db is not None
    return meta,row
for actor in ('Adi','Mira','Sol','Dee','Eve'):
    for task in ('interpret','narrate'):
        meta,row=start('first-game',actor,task)
        row.finish('A reply.', 'response_received')
db=SessionDB(db_path=runtime/'state.db')
assert db._conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 1
assert db._conn.execute('SELECT COUNT(*) FROM messages').fetchone()[0] == 20
assert db._conn.execute('SELECT COUNT(*) FROM dnd_requests').fetchone()[0] == 10
assert db._conn.execute('SELECT ended_at FROM sessions').fetchone()[0] is None
# A paused adventure must not be reaped simply because it began >120s ago.
db._conn.execute('UPDATE sessions SET started_at=?',(time.time()-3600,))
db.close()
failed,pending=start('first-game')
h.finish_interrupted(runtime/'state.db', failed['request_id'], 'timeout')
pending.finish('Late reply must not overwrite the timeout.', 'response_received')
meta,row=start('first-game')
row.finish('The next request still works.', 'response_received')
db=SessionDB(db_path=runtime/'state.db')
assert db._conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 1
assert db._conn.execute('SELECT ended_at FROM sessions').fetchone()[0] is None
assert db._conn.execute('SELECT end_reason FROM dnd_requests WHERE request_id=?',(failed['request_id'],)).fetchone()[0]=='timeout'
assert 'timeout' in db._conn.execute('SELECT content FROM messages WHERE platform_message_id=?',(failed['request_id']+':input',)).fetchone()[0]
assert not db._conn.execute('SELECT 1 FROM messages WHERE content LIKE "Late reply%"').fetchone()
db.close()
h.end_adventure(runtime/'state.db','first-game','complete')
other,row=start('second-game');row.finish('A new adventure.', 'response_received')
db=SessionDB(db_path=runtime/'state.db')
assert db._conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 2
assert db._conn.execute('SELECT end_reason FROM sessions WHERE id=?',(meta['session_id'],)).fetchone()[0]=='complete'
assert db._conn.execute('SELECT ended_at FROM sessions WHERE id=?',(other['session_id'],)).fetchone()[0] is None
db.close()
# More than the per-adventure limit retains complete request/reply pairs.
h.MAX_REQUESTS=3
for index in range(6):
    meta,row=start('second-game');row.finish('Reply '+str(index),'response_received')
db=SessionDB(db_path=runtime/'state.db')
assert db._conn.execute('SELECT COUNT(*) FROM dnd_requests WHERE session_id=?',(other['session_id'],)).fetchone()[0]==3
assert db._conn.execute('SELECT message_count FROM sessions WHERE id=?',(other['session_id'],)).fetchone()[0]==6
assert db._conn.execute('SELECT COUNT(*) FROM messages WHERE session_id=?',(other['session_id'],)).fetchone()[0]==6
# Full-text lookup still works after native message deletion triggers.
assert db._conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
db.close()
'''
            result=subprocess.run([str(python), '-c', program, str(installation), directory],
                                  cwd=ROOT, text=True, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
