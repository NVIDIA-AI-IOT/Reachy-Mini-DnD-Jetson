#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Back up and group legacy observer requests into one native session per game.

Stop game writes before applying. Dry-run is the default; --apply requires a new
backup path. Personal/native sessions are outside this migration's scope.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from hermes.session_history import LOCATIONS, REQUEST_ID, _heading, adventure_session_id


COUNTERS = ('tool_call_count', 'input_tokens', 'output_tokens', 'cache_read_tokens',
            'cache_write_tokens', 'reasoning_tokens', 'api_call_count')


def _object(value):
    try:
        value = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _groups(connection, adventure_id):
    groups = defaultdict(list)
    prefix = re.sub(r'[^a-zA-Z0-9_-]', '', adventure_id)[:12] if adventure_id else None
    for row in connection.execute("SELECT * FROM sessions WHERE source='cli' ORDER BY started_at,id"):
        row = dict(row)
        config = _object(row['model_config'])
        legacy = config.get('adventure_id')
        if (not REQUEST_ID.fullmatch(row['id']) or config.get('dnd_observer') is not True
                or config.get('history_version') == 2 or not isinstance(legacy, str) or not legacy):
            continue
        target = adventure_id if prefix and legacy == prefix else legacy
        groups[target].append(row)
    return groups


def _backup(connection, source, path):
    path = Path(path).resolve()
    if path == source.resolve():
        raise ValueError('The backup must be a different, new file.')
    # Never overwrite an earlier backup; keep transcripts private at creation.
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        backup = sqlite3.connect(path)
        try:
            connection.backup(backup)
            if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Backup integrity check failed.')
        finally:
            backup.close()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


def _details(row, messages):
    config = _object(row['model_config'])
    payload = next((_object(m['api_content'] if m['api_content'] is not None else m['content'])
                    for m in messages if m['role'] == 'user'), {})
    actor = payload.get('actor')
    actor = actor.get('name') if isinstance(actor, dict) else None
    title = str(row.get('title') or '').split(' · ')
    stage = config.get('stage_index')
    location = LOCATIONS[stage] if type(stage) is int and 0 <= stage < len(LOCATIONS) else 'Adventure'
    return {'request_id': row['id'], 'task': config.get('task', 'narrate'),
            'actor': actor or title[0] or 'Hero', 'location': location,
            'stage_index': stage, 'revision': config.get('revision'),
            'loaded_skills': config.get('loaded_skills', []),
            # Keep original session metadata, including counters and request title.
            'legacy_session': row}


def _move_messages(connection, rows, session_id):
    for legacy in rows:
        messages = [dict(row) for row in connection.execute(
            'SELECT * FROM messages WHERE session_id=? ORDER BY timestamp,id', (legacy['id'],))]
        details = _details(legacy, messages)
        user_id = next((m['id'] for m in messages if m['role'] == 'user'), None)
        connection.execute('INSERT INTO dnd_requests VALUES (?, ?, ?, ?, ?, ?, ?)',
            (legacy['id'], session_id, user_id, legacy['started_at'], legacy['ended_at'],
             legacy['end_reason'], json.dumps(details, ensure_ascii=False)))
        for message in messages:
            display = _object(message['display_metadata'])
            if message['display_metadata'] and not display:
                display['legacy_display_metadata'] = message['display_metadata']
            content = message['content']
            api_content = message['api_content']
            platform_id = message['platform_message_id']
            if message['role'] == 'user':
                # Preserve both exact model input and any original display text.
                original = content if content is not None else ''
                if api_content is None:
                    api_content = original
                fence = '`' * max(3, 1 + max((len(s) for s in re.findall(r'`+', original)), default=0))
                content = f'{_heading(details)}\n\n{fence}json\n{original}\n{fence}'
                display['dnd_request'] = {k: v for k, v in details.items() if k != 'legacy_session'}
                platform_id = platform_id or legacy['id'] + ':input'
            elif message['role'] == 'assistant':
                display.update(dnd_request_id=legacy['id'], end_reason=legacy['end_reason'])
                platform_id = platform_id or legacy['id'] + ':output'
            # UPDATE preserves IDs, timestamps, token details, and native FTS
            # triggers. Moving before deleting prevents ON DELETE CASCADE loss.
            connection.execute('UPDATE messages SET session_id=?,content=?,api_content=?, '
                               'display_metadata=?,platform_message_id=? WHERE id=?',
                               (session_id, content, api_content, json.dumps(display, ensure_ascii=False),
                                platform_id, message['id']))
        connection.execute("DELETE FROM sessions WHERE id=? AND source='cli'", (legacy['id'],))


def _merge(connection, adventure, rows, mapped_adventure, end_reason):
    identifier = adventure_session_id(adventure)
    existing = connection.execute('SELECT * FROM sessions WHERE id=?', (identifier,)).fetchone()
    created = existing is None
    if existing:
        existing = dict(existing)
        config = _object(existing['model_config'])
        if (existing['source'] != 'cli' or config.get('dnd_observer') is not True
                or config.get('history_version') != 2 or config.get('adventure_id') != adventure):
            raise ValueError('Target session ID conflicts with a nonmatching session.')
    else:
        columns = {row[1] for row in connection.execute('PRAGMA table_info(sessions)')}
        values = {'id': identifier, 'source': 'cli', 'model': rows[0].get('model'),
                  'model_config': json.dumps({'dnd_observer': True, 'history_version': 2,
                                             'adventure_id': adventure}),
                  'title': f'Blackthorn Keep · {identifier[4:]}',
                  'started_at': min(row['started_at'] for row in rows)}
        values = {key: value for key, value in values.items() if key in columns}
        connection.execute('INSERT INTO sessions (' + ','.join(values) + ') VALUES (' +
                           ','.join('?' for _ in values) + ')', tuple(values.values()))
        existing = dict(connection.execute('SELECT * FROM sessions WHERE id=?', (identifier,)).fetchone())
    _move_messages(connection, rows, identifier)
    times = connection.execute('SELECT COUNT(*),MIN(timestamp),MAX(timestamp) FROM messages WHERE session_id=?',
                               (identifier,)).fetchone()
    updates = {'message_count': times[0],
               'started_at': min([existing['started_at']] + [row['started_at'] for row in rows])}
    for column in COUNTERS:
        if column in existing:
            updates[column] = (existing[column] or 0) + sum(row.get(column) or 0 for row in rows)
    activity = max([times[2] or updates['started_at']] + [row['ended_at'] or row['started_at'] for row in rows])
    if 'last_activity_at' in existing:
        updates['last_activity_at'] = max(activity, existing.get('last_activity_at') or 0)
    # Legacy request endings are not evidence that the adventure itself won.
    # A caller may supply a known mapped game's actual terminal reason.
    if created or (adventure == mapped_adventure and end_reason in {'complete', 'reset'}):
        updates.update(ended_at=activity, end_reason=end_reason if adventure == mapped_adventure else 'migrated')
    connection.execute('UPDATE sessions SET ' + ','.join(key + '=?' for key in updates) + ' WHERE id=?',
                       (*updates.values(), identifier))


def migrate(db_path, *, apply=False, backup=None, adventure_id=None, adventure_end_reason='migrated'):
    source = Path(db_path).resolve()
    if apply and backup is None:
        raise ValueError('--apply requires --backup pointing to a new file.')
    if adventure_id is not None and (not adventure_id or len(adventure_id) > 128):
        raise ValueError('Supply the full adventure ID, at most 128 characters.')
    if adventure_end_reason not in {'migrated', 'complete', 'reset'}:
        raise ValueError('Invalid adventure end reason.')
    connection = sqlite3.connect(source.as_uri() + ('?mode=rw' if apply else '?mode=ro'), uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA foreign_keys=ON')
        groups = _groups(connection, adventure_id)
        report = {'applied': apply, 'legacy_sessions': sum(map(len, groups.values())),
                  'adventures': len(groups), 'backup': None,
                  'groups': [{'adventure_id': key, 'session_id': adventure_session_id(key), 'requests': len(rows)}
                             for key, rows in groups.items()]}
        if not apply:
            return report
        report['backup'] = str(_backup(connection, source, backup))
        connection.execute('BEGIN IMMEDIATE')
        try:
            # Re-evaluate after obtaining the write lock; all changes stay atomic.
            groups = _groups(connection, adventure_id)
            if groups:
                connection.execute('''CREATE TABLE IF NOT EXISTS dnd_requests (
                    request_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    user_message_id INTEGER, started_at REAL NOT NULL, finished_at REAL, end_reason TEXT,
                    metadata TEXT NOT NULL)''')
                connection.execute('CREATE INDEX IF NOT EXISTS dnd_requests_session ON dnd_requests(session_id,started_at)')
            for adventure, rows in groups.items():
                _merge(connection, adventure, rows, adventure_id, adventure_end_reason)
            if connection.execute('PRAGMA foreign_key_check').fetchone():
                raise RuntimeError('Foreign-key check failed; migration rolled back.')
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        report.update(legacy_sessions=sum(map(len, groups.values())), adventures=len(groups),
                      groups=[{'adventure_id': key, 'session_id': adventure_session_id(key), 'requests': len(rows)}
                              for key, rows in groups.items()])
        return report
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('--apply', action='store_true', help='Apply after creating a required SQLite backup.')
    parser.add_argument('--backup', type=Path, help='New backup file; existing paths are never overwritten.')
    parser.add_argument('--adventure-id', help='Map a legacy 12-character prefix to this full game ID.')
    parser.add_argument('--adventure-end-reason', choices=('migrated', 'complete', 'reset'), default='migrated')
    args = parser.parse_args()
    try:
        report = migrate(args.database, apply=args.apply, backup=args.backup, adventure_id=args.adventure_id,
                         adventure_end_reason=args.adventure_end_reason)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        parser.exit(1, f'Migration failed: {exc}\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
