# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Legacy migration preserves native transcripts and search indexes atomically."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from hermes.session_history import adventure_session_id

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('group_history', ROOT / 'hermes/scripts/group-history.py')
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)

SCHEMA = '''
CREATE TABLE sessions (
 id TEXT PRIMARY KEY, source TEXT NOT NULL, model TEXT, model_config TEXT,
 started_at REAL NOT NULL, ended_at REAL, end_reason TEXT, message_count INTEGER DEFAULT 0,
 tool_call_count INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
 title TEXT UNIQUE, last_activity_at REAL, api_call_count INTEGER DEFAULT 0);
CREATE TABLE messages (
 id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 role TEXT NOT NULL, content TEXT, timestamp REAL NOT NULL, api_content TEXT,
 display_metadata TEXT, platform_message_id TEXT, token_count INTEGER);
CREATE VIRTUAL TABLE messages_fts USING fts5(content,content='messages',content_rowid='id');
CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages BEGIN
 INSERT INTO messages_fts(rowid,content) VALUES(new.id,new.content); END;
CREATE TRIGGER messages_fts_update AFTER UPDATE OF content ON messages BEGIN
 INSERT INTO messages_fts(messages_fts,rowid,content) VALUES('delete',old.id,old.content);
 INSERT INTO messages_fts(rowid,content) VALUES(new.id,new.content); END;
CREATE TRIGGER messages_fts_delete AFTER DELETE ON messages BEGIN
 INSERT INTO messages_fts(messages_fts,rowid,content) VALUES('delete',old.id,old.content); END;
'''


def seed(db):
    full = 'abcdef0123456789full-game-id'
    data = [
        ('dnd-' + 'a' * 32, 'cli', {'dnd_observer': True, 'adventure_id': full[:12], 'task': 'interpret',
            'stage_index': 0, 'revision': 3, 'loaded_skills': [{'name': 'dnd-conversation', 'sha256': 'a' * 64}]}),
        ('dnd-' + 'b' * 32, 'cli', {'dnd_observer': True, 'adventure_id': full[:12], 'task': 'narrate',
            'stage_index': 1, 'revision': 5, 'loaded_skills': [{'name': 'dnd-narration', 'sha256': 'b' * 64}]}),
        ('dnd-' + 'c' * 32, 'cli', {'dnd_observer': True, 'adventure_id': 'other-game', 'task': 'interpret'}),
        ('dnd-' + 'd' * 32, 'telegram', {'dnd_observer': True, 'adventure_id': full[:12]}),
        ('dnd-' + 'e' * 32, 'cli', {}),
        ('personal-native', 'cli', {'dnd_observer': True, 'adventure_id': full[:12]}),
    ]
    for index, (identifier, source, config) in enumerate(data):
        start = 100 + index * 10
        db.execute('INSERT INTO sessions (id,source,model,model_config,started_at,ended_at,end_reason, '
                   'message_count,tool_call_count,input_tokens,output_tokens,title,api_call_count) '
                   'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (identifier, source, 'nemotron', json.dumps(config), start, start + 2, 'response_received',
                    2, 0, 20 + index, 10 + index, f'Adi · Gate · request {index}', 1))
        payload = json.dumps({'actor': {'name': 'Adi'}, 'message': f'Examine moonstone{index} ``` marker'})
        db.execute('INSERT INTO messages(session_id,role,content,timestamp,token_count) VALUES(?,?,?,?,?)',
                   (identifier, 'user', payload, start + .1, 20 + index))
        db.execute('INSERT INTO messages(session_id,role,content,timestamp,token_count) VALUES(?,?,?,?,?)',
                   (identifier, 'assistant', f'Original reply {index}.', start + 1, 10 + index))
    db.commit()
    return full


class HistoryMigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'state.db'
        with sqlite3.connect(self.path) as db:
            db.executescript(SCHEMA)
            self.full = seed(db)

    def snapshot(self, path=None):
        with sqlite3.connect(path or self.path) as db:
            return '\n'.join(db.iterdump())

    def apply(self, **kwargs):
        return MIGRATION.migrate(self.path, apply=True, backup=self.path.with_suffix('.backup'), **kwargs)

    def test_default_dry_run_changes_nothing_and_requires_backup_to_apply(self):
        before = self.snapshot()
        report = MIGRATION.migrate(self.path)
        self.assertEqual((report['legacy_sessions'], report['adventures'], report['applied']), (3, 2, False))
        self.assertEqual(self.snapshot(), before)
        with self.assertRaisesRegex(ValueError, 'backup'):
            MIGRATION.migrate(self.path, apply=True)
        self.assertEqual(self.snapshot(), before)

    def test_backup_original_transcripts_metadata_timestamps_counts_and_fts_survive(self):
        before = self.snapshot()
        with sqlite3.connect(self.path) as db:
            db.row_factory = sqlite3.Row
            originals = {row['id']: dict(row) for row in db.execute('SELECT * FROM messages')}
            foreign = [dict(row) for row in db.execute("SELECT * FROM sessions WHERE id NOT IN (?,?,?)",
                       tuple('dnd-' + c * 32 for c in 'abc'))]
            triggers = db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' ORDER BY name").fetchall()
        report = self.apply(adventure_id=self.full, adventure_end_reason='complete')
        self.assertTrue(report['applied'])
        self.assertEqual(self.snapshot(report['backup']), before)
        self.assertEqual(Path(report['backup']).stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(self.path) as db:
            db.row_factory = sqlite3.Row
            group = dict(db.execute('SELECT * FROM sessions WHERE id=?', (adventure_session_id(self.full),)).fetchone())
            self.assertEqual((group['message_count'], group['input_tokens'], group['output_tokens'], group['api_call_count']),
                             (4, 41, 21, 2))
            self.assertEqual((group['started_at'], group['ended_at'], group['end_reason']), (100, 112, 'complete'))
            self.assertEqual(json.loads(group['model_config']),
                             {'dnd_observer': True, 'history_version': 2, 'adventure_id': self.full})
            messages = [dict(row) for row in db.execute('SELECT * FROM messages ORDER BY id')]
            self.assertEqual(len(messages), len(originals))
            for row in messages:
                old = originals[row['id']]
                self.assertEqual((row['timestamp'], row['role'], row['token_count']),
                                 (old['timestamp'], old['role'], old['token_count']))
                if old['session_id'] in ('dnd-' + c * 32 for c in 'abc') and row['role'] == 'user':
                    self.assertEqual(row['api_content'], old['content'])
                    self.assertIn('Adi ·', row['content'])
                    self.assertIn(old['session_id'][4:], row['content'])
                    self.assertIn('\n````json\n' + old['content'] + '\n````', row['content'])
                else:
                    self.assertEqual(row['content'], old['content'])
            for row in foreign:
                self.assertEqual(dict(db.execute('SELECT * FROM sessions WHERE id=?', (row['id'],)).fetchone()), row)
                for msg in db.execute('SELECT * FROM messages WHERE session_id=?', (row['id'],)):
                    self.assertEqual(dict(msg), originals[msg['id']])
            reqs = [dict(row) for row in db.execute('SELECT * FROM dnd_requests ORDER BY request_id')]
            self.assertEqual(len(reqs), 3)
            details = json.loads(reqs[0]['metadata'])
            self.assertEqual(details['loaded_skills'][0]['name'], 'dnd-conversation')
            self.assertEqual(details['revision'], 3)
            self.assertEqual(reqs[0]['finished_at'], 102)
            self.assertEqual(details['legacy_session']['message_count'], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH 'moonstone0'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH 'interpret'").fetchone()[0], 2)
            db.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('integrity-check',1)")
            self.assertEqual([tuple(row) for row in db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' ORDER BY name")],
                             [tuple(row) for row in triggers])
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_idempotent_and_existing_backup_never_overwritten(self):
        self.apply()
        before = self.snapshot()
        dry = MIGRATION.migrate(self.path)
        self.assertEqual(dry['legacy_sessions'], 0)
        with self.assertRaises(FileExistsError):
            self.apply()
        self.assertEqual(self.snapshot(), before)
        report = MIGRATION.migrate(self.path, apply=True, backup=self.path.with_suffix('.second-backup'))
        self.assertEqual(report['legacy_sessions'], 0)
        self.assertEqual(self.snapshot(), before)

    def test_target_collision_rolls_back_every_group_and_keeps_backup(self):
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO sessions(id,source,started_at,model_config) VALUES(?,?,?,?)',
                       (adventure_session_id('other-game'), 'cli', 99, '{}'))
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'conflicts'):
            self.apply()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.snapshot(self.path.with_suffix('.backup')), before)

    def test_merging_into_existing_group_preserves_active_lifecycle_and_new_messages(self):
        grouped = adventure_session_id(self.full)
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO sessions(id,source,model_config,started_at,message_count,title) '
                       'VALUES(?,?,?,?,?,?)',
                       (grouped, 'cli', json.dumps({'dnd_observer': True, 'history_version': 2,
                                                   'adventure_id': self.full}), 90, 1, 'Existing game title'))
            db.execute('INSERT INTO messages(session_id,role,content,timestamp) VALUES(?,?,?,?)',
                       (grouped, 'assistant', 'A newer grouped reply.', 200))
        self.apply(adventure_id=self.full)
        with sqlite3.connect(self.path) as db:
            row = db.execute('SELECT message_count,started_at,ended_at,end_reason,title FROM sessions WHERE id=?',
                             (grouped,)).fetchone()
            self.assertEqual(row, (5, 90, None, None, 'Existing game title'))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM messages WHERE content=?',
                                        ('A newer grouped reply.',)).fetchone()[0], 1)
        self.assertEqual(MIGRATION.migrate(self.path, adventure_id=self.full)['legacy_sessions'], 0)

    def test_cli_dry_run_is_reproducible(self):
        result = subprocess.run([os.sys.executable, str(ROOT / 'hermes/scripts/group-history.py'), str(self.path)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['legacy_sessions'], 3)


class NativeSchemaMigrationTests(unittest.TestCase):
    def test_installed_native_schema_fts_and_transcript_reader(self):
        installation = Path(os.environ.get('DND_HERMES_DIR', '/home/jetson/.hermes/hermes-agent'))
        python = Path(os.environ.get('DND_HERMES_PYTHON', str(installation / 'venv/bin/python')))
        if not python.is_file() or not (installation / 'hermes_state.py').is_file():
            self.skipTest('Installed Hermes is needed for native SQLite integration.')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.db'
            code = '''import sys
from pathlib import Path
from tests.test_history_migration import seed
sys.path.insert(0, sys.argv[1])
from hermes_state import SessionDB
store=SessionDB(db_path=Path(sys.argv[2]))
seed(store._conn)
store.close()
'''
            created = subprocess.run([str(python), '-c', code, str(installation), str(path)], cwd=ROOT,
                                     capture_output=True, text=True, timeout=30)
            self.assertEqual(created.returncode, 0, created.stderr)
            report = MIGRATION.migrate(path, apply=True, backup=Path(directory) / 'backup.db')
            self.assertEqual(report['legacy_sessions'], 3)
            check = '''import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hermes_state import SessionDB
store=SessionDB(db_path=Path(sys.argv[2]))
messages=store.get_messages(sys.argv[3])
assert len(messages)==4, len(messages)
assert 'Adi' in messages[0]['content']
assert store._conn.execute("SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH 'moonstone0'").fetchone()[0]==1
store._conn.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('integrity-check',1)")
store.close()
'''
            checked = subprocess.run([str(python), '-c', check, str(installation), str(path),
                                      adventure_session_id('abcdef012345')], cwd=ROOT,
                                     capture_output=True, text=True, timeout=30)
            self.assertEqual(checked.returncode, 0, checked.stderr)


if __name__ == '__main__':
    unittest.main()
