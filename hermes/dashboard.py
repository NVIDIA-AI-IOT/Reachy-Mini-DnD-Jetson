# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Serve the installed Hermes UI over a deliberately small read-only API.

No Hermes web server is started. Only this game's request history and authored
gameplay skills are exposed;
none of the original dashboard's administrative handlers are imported.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
import math
import time
import mimetypes
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit

from hermes.game_skills import read_skill, skill_catalog

PREFIX = '/hermes'
PROFILE = 'game'
SCOPE = ("s.source = 'cli' AND s.id GLOB 'dnd-*' AND length(s.id)=36 "
         "AND substr(s.id,5) NOT GLOB '*[^0-9a-f]*'")
ASSET_ROOTS = ('assets/', 'fonts/', 'fonts-terminal/', 'ds-assets/')
ASSET_TYPES = {'.js', '.css', '.woff', '.woff2', '.ttf', '.otf', '.svg',
               '.png', '.jpg', '.jpeg', '.webp', '.gif', '.ico'}
MAX_ASSET_BYTES = 8 * 1024 * 1024
MAX_MESSAGES = 400
MAX_CONTENT = 65536
VIEWER_BUILD = {'version': 1, 'hermes_revision': 'b3aa561faffd64f05436e429a6415d175e534ec9'}

# Public UI settings for the native frontend's explicit game-viewer mode.
# This never creates a terminal session or exposes administrator credentials.
BOOTSTRAP = b"""window.__HERMES_BASE_PATH__ = '/hermes';
window.__HERMES_AUTH_REQUIRED__ = false;
window.__HERMES_DASHBOARD_EMBEDDED_CHAT__ = false;
window.__HERMES_GAME_VIEWER__ = true;
"""
VIEWER_PAGES = frozenset(('', 'sessions', 'skills', 'models', 'logs', 'index.html'))
# Old bookmarks get the working viewer, whose router redirects to Sessions.
UNSUPPORTED_PAGES = frozenset(('chat', 'files', 'analytics', 'cron', 'plugins',
    'mcp', 'pairing', 'channels', 'webhooks', 'system', 'profiles', 'profiles/new',
    'config', 'env', 'docs'))



class HermesDashboard:
    """A small adapter with no network, model, subprocess or write capability."""

    def __init__(self, hermes_dir: Path, state_db: Path, model_id: str | None = None):
        self.hermes_dir = Path(hermes_dir).resolve()
        self.dist = (self.hermes_dir / 'hermes_cli/web_dist').resolve()
        self.state_db = Path(state_db).absolute()
        self.model_id = model_id if isinstance(model_id, str) and 0 < len(model_id) <= 128 and all(32 <= ord(c) < 127 for c in model_id) else None
        self.provider = 'Local llama.cpp' if self.model_id else None
        self.version = ''
        self.release_date = ''
        try:
            metadata = (self.hermes_dir / 'hermes_cli/__init__.py').read_text()
            for name, attribute in [('__version__', 'version'),
                                    ('__release_date__', 'release_date')]:
                match = re.search(r'^' + name + r'\s*=\s*[\'"]([^\'"\n]+)', metadata, re.M)
                if match:
                    setattr(self, attribute, match.group(1)[:40])
        except OSError:
            pass

    def _asset_path(self, relative: str) -> Path | None:
        candidate = (self.dist / relative).resolve()
        if not candidate.is_relative_to(self.dist) or not candidate.is_file():
            return None
        if candidate.stat().st_size > MAX_ASSET_BYTES:
            return None
        return candidate

    def _viewer_build_ready(self):
        marker = self._asset_path('reachy-game-viewer.json')
        if marker is None or marker.stat().st_size > 512:
            return False
        try:
            return json.loads(marker.read_bytes()) == VIEWER_BUILD
        except (ValueError, UnicodeError):
            return False

    def status(self) -> dict:
        try:
            available = self._asset_path('index.html') is not None and self._viewer_build_ready()
        except OSError:
            available = False
        result = {'available': available, 'read_only': True,
                  'url': PREFIX + '/sessions', 'version': self.version,
                  'message': 'Hermes dashboard · game requests, model usage and skills · view only.' if available
                  else 'The Hermes game-viewer bundle needs to be built. Run hermes/scripts/build-dashboard.sh.'}
        if available and not self.state_db.is_file():
            result['message'] = 'Ready. Hermes requests will appear after the next conversation.'
        return result

    @staticmethod
    def _json(value, status: int = 200) -> tuple[int, str, bytes]:
        return status, 'application/json; charset=utf-8', json.dumps(value, ensure_ascii=False).encode()

    @classmethod
    def _denied(cls):
        return cls._json({'detail': 'This viewer only permits reading game sessions, model usage, request logs and gameplay skills.'}, 403)

    def handle(self, path: str, method: str = 'GET') -> tuple[int, str, bytes]:
        """Handle an undecoded request target, including its optional query."""
        if method != 'GET' or len(path) > 4096 or any(ord(c) < 32 for c in path):
            return self._denied()
        try:
            parsed = urlsplit(path)
            route = parsed.path
            # Native assets and our generated IDs use only literal ASCII paths.
            # Reject ambiguous encodings rather than attempting repeated decoding.
            if (parsed.scheme or parsed.netloc or parsed.fragment or '%' in route
                    or '\\' in route or '//' in route
                    or any(part in ('.', '..') for part in route.split('/'))
                    or not (route == PREFIX or route.startswith(PREFIX + '/'))):
                return self._denied()
            query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=20)
            if any(len(values) != 1 for values in query.values()):
                return self._denied()
            if query.get('profile', [''])[0] not in ('', PROFILE):
                return self._denied()
            relative = route[len(PREFIX):].lstrip('/')
            if relative in VIEWER_PAGES or relative in UNSUPPORTED_PAGES:
                return self._index()
            if relative == 'viewer-config.js' and not query:
                return 200, 'text/javascript; charset=utf-8', BOOTSTRAP
            if relative.startswith('api/'):
                return self._api('/' + relative, query)
            if not query and (relative == 'favicon.ico' or
                              relative.startswith(ASSET_ROOTS)):
                return self._asset(relative)
        except (OSError, ValueError, sqlite3.Error):
            return self._json({'detail': 'Game request history is temporarily unavailable.'}, 503)
        return self._denied()

    def _index(self):
        target = self._asset_path('index.html')
        if target is None or not self._viewer_build_ready():
            return self._json({'detail': 'The Hermes game-viewer bundle needs to be built. Run hermes/scripts/build-dashboard.sh.'}, 503)
        html = target.read_text(encoding='utf-8')
        # The same prefix adaptation as Hermes's original web_server.mount_spa.
        for root in ASSET_ROOTS:
            for attr in ('href', 'src'):
                html = html.replace(f'{attr}="/{root}', f'{attr}="{PREFIX}/{root}')
        html = html.replace('href="/favicon.ico"', f'href="{PREFIX}/favicon.ico"')
        html = html.replace('<head>', '<head><script src="/hermes/viewer-config.js"></script>', 1)
        return 200, 'text/html; charset=utf-8', html.encode()

    def _asset(self, relative):
        if Path(relative).suffix.lower() not in ASSET_TYPES:
            return self._denied()
        target = self._asset_path(relative)
        if target is None:
            return self._json({'detail': 'Dashboard asset not found.'}, 404)
        body = target.read_bytes()
        content_type = mimetypes.guess_type(relative)[0] or 'application/octet-stream'
        if target.suffix == '.js':
            # Vite's lazy module-preload map contains root-relative asset
            # names. Prefix those URLs as well as the HTML/CSS references.
            text = body.decode('utf-8')
            text = re.sub(r"([\"'`])assets/", r"\1hermes/assets/", text)
            body = text.encode()
        if target.suffix == '.css':
            # Font URLs in the upstream CSS are absolute; keep them scoped to
            # this mounted UI without exposing a second root-level asset route.
            text = body.decode('utf-8')
            for root in ASSET_ROOTS:
                text = text.replace('url(/' + root, 'url(' + PREFIX + '/' + root)
                text = text.replace("url('/" + root, "url('" + PREFIX + '/' + root)
                text = text.replace('url("/' + root, 'url("' + PREFIX + '/' + root)
            body = text.encode()
        return 200, content_type, body

    def _connect(self):
        if not self.state_db.is_file():
            return None
        connection = sqlite3.connect(self.state_db.as_uri() + '?mode=ro', uri=True, timeout=0.2)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA query_only = ON')
            connection.execute('PRAGMA busy_timeout = 200')
            tables = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('sessions','messages')")}
            if tables != {'sessions', 'messages'}:
                connection.close()
                return None
            return connection
        except sqlite3.Error:
            connection.close()
            raise

    def _read(self, operation):
        connection = self._connect()
        if connection is None:
            return operation(None)
        try:
            return operation(connection)
        finally:
            connection.close()

    @staticmethod
    def _where(query):
        clauses, args = [SCOPE], []
        for key, exclude in (('source', False), ('sources', False), ('exclude_sources', True)):
            sources = [item for item in query.get(key, [''])[0].split(',') if item]
            if sources:
                placeholders = ','.join('?' for _ in sources)
                clauses.append(f's.source {"NOT IN" if exclude else "IN"} ({placeholders})')
                args.extend(sources)
        return ' AND '.join(clauses), args

    @staticmethod
    def _rows(db, where, args, limit=50, offset=0, recent=False):
        if db is None:
            return []
        order = 'last_active' if recent else 's.started_at'
        # Explicit columns intentionally exclude system prompts, connection
        # settings, origin metadata, filesystem paths and hidden reasoning.
        rows = db.execute(f'''
            SELECT s.id, s.source, s.model, s.title, s.started_at, s.ended_at,
                   s.message_count, s.tool_call_count, s.input_tokens, s.output_tokens,
                   COALESCE((SELECT MAX(timestamp) FROM messages WHERE session_id=s.id), s.started_at) AS last_active,
                   (SELECT substr(content,1,160) FROM messages WHERE session_id=s.id AND role='user' ORDER BY id LIMIT 1) AS preview
            FROM sessions s WHERE {where}
            ORDER BY {order} DESC, s.id DESC LIMIT ? OFFSET ?
        ''', [*args, limit, offset]).fetchall()
        return [dict(row, is_active=row['ended_at'] is None) for row in rows]

    def _stats(self, db):
        if db is None:
            return {'total': 0, 'active_store': 0, 'archived': 0, 'messages': 0, 'by_source': {}}
        row = db.execute(f'SELECT COUNT(*), COALESCE(SUM(message_count),0) FROM sessions s WHERE {SCOPE}').fetchone()
        return {'total': row[0], 'active_store': row[0], 'archived': 0,
                'messages': row[1], 'by_source': {'cli': row[0]} if row[0] else {}}

    def _models(self, db, days):
        rows = [] if db is None else db.execute(f"""
            SELECT s.model, COUNT(*) AS sessions, MAX(s.started_at) AS last_used_at
            FROM sessions s WHERE {SCOPE} AND s.started_at >= ?
            GROUP BY s.model ORDER BY sessions DESC, s.model
        """, [time.time() - days * 86400]).fetchall()
        models = []
        for row in rows:
            models.append({'model': row['model'] or 'Not recorded',
                'provider': self.provider if row['model'] == self.model_id else 'Not recorded',
                'sessions': row['sessions'], 'last_used_at': row['last_used_at'],
                # These optional native dashboard metrics are not recorded by
                # this request observer. The viewer hides token/cost analytics.
                'input_tokens': 0, 'output_tokens': 0, 'cache_read_tokens': 0,
                'reasoning_tokens': 0, 'estimated_cost': 0, 'actual_cost': 0,
                'api_calls': 0, 'tool_calls': 0, 'avg_tokens_per_session': 0,
                'capabilities': {}})
        return {'models': models, 'period_days': days,
            'metrics_available': ['sessions', 'last_used_at'],
            'totals': {'distinct_models': len(models),
                'total_sessions': sum(row['sessions'] for row in models),
                'total_input': 0, 'total_output': 0, 'total_cache_read': 0,
                'total_reasoning': 0, 'total_estimated_cost': 0,
                'total_actual_cost': 0, 'total_api_calls': 0}}

    @staticmethod
    def _public_label(value, limit=120):
        # These labels also appear in Sessions. Strip control characters and
        # newlines so a player name cannot create another apparent log event.
        return ''.join(c for c in str(value or '') if 32 <= ord(c) < 127)[:limit]

    def _logs(self, db, limit, level):
        if db is None or level not in ('ALL', 'INFO'):
            return {'lines': [], 'source': 'game_request_history'}
        rows = db.execute(f"""
            SELECT s.id, s.title, s.model, s.started_at, s.ended_at, s.message_count
            FROM sessions s WHERE {SCOPE}
            ORDER BY s.started_at DESC, s.id DESC LIMIT ?
        """, [limit]).fetchall()
        lines = []
        for row in reversed(rows):
            start, end = row['started_at'], row['ended_at']
            if not isinstance(start, (int, float)) or not math.isfinite(start):
                continue
            try:
                stamp = datetime.fromtimestamp(start, timezone.utc).isoformat(timespec='seconds')
            except (ValueError, OSError, OverflowError):
                continue
            finished = isinstance(end, (int, float)) and math.isfinite(end) and end >= start
            duration = f'; elapsed={end-start:.2f}s' if finished else ''
            lines.append(f"[{stamp}] [INFO] [agent] {row['id']} "
                f"{self._public_label(row['title'])} | model={self._public_label(row['model'])} | "
                f"{'finished' if finished else 'started'}{duration}; messages={int(row['message_count'] or 0)}")
        return {'lines': lines, 'source': 'game_request_history'}

    def _api(self, route, query):
        if route == '/api/model/auxiliary' and set(query) <= {'profile'}:
            return self._json({'main': {'provider': self.provider or '',
                                       'model': self.model_id or ''}, 'tasks': []})
        if route == '/api/analytics/models' and set(query) <= {'profile', 'days'}:
            days = query.get('days', ['30'])[0]
            if days not in ('7', '30', '90'):
                return self._denied()
            return self._json(self._read(lambda db: self._models(db, int(days))))
        if route == '/api/logs' and set(query) <= {'profile', 'file', 'lines', 'level', 'component'}:
            count = query.get('lines', ['100'])[0]
            level = query.get('level', ['ALL'])[0]
            if (query.get('file', ['agent'])[0] != 'agent'
                    or query.get('component', ['all'])[0] not in ('all', 'agent')
                    or count not in ('50', '100', '200', '500')
                    or level not in ('ALL', 'DEBUG', 'INFO', 'WARNING', 'ERROR')):
                return self._denied()
            return self._json(self._read(lambda db: self._logs(db, int(count), level)))
        # These are the same project-owned documents selected for game turns.
        # Never enumerate personal Hermes skills or accept a caller's file path.
        if route == '/api/skills' and set(query) <= {'profile'}:
            return self._json(skill_catalog())
        if route == '/api/skills/content' and set(query) <= {'profile', 'name'}:
            name = query.get('name', [''])[0]
            names = {skill['name'] for skill in skill_catalog()}
            if name not in names:
                return self._json({'detail': 'Gameplay skill not found.'}, 404)
            return self._json({'name': name, 'content': read_skill(name),
                               'path': f'hermes/skills/{name}/SKILL.md'})
        if route == '/api/tools/toolsets' and set(query) <= {'profile'}:
            # Required alongside /api/skills by the native Skills page. The
            # game worker does not expose Hermes's general-purpose toolsets.
            return self._json([])
        # Metadata is fixed for the viewer, never read from personal profiles,
        # dashboard plugins, user themes, gateways, config or environment files.
        metadata = {
            '/api/profiles': {'profiles': [{'name': PROFILE, 'path': '', 'is_default': True,
                'model': self.model_id, 'provider': self.provider, 'has_env': False, 'skill_count': 0,
                'gateway_running': False, 'description': 'D&D game request history',
                'description_auto': False, 'distribution_name': None,
                'distribution_version': None, 'distribution_source': None, 'has_alias': False}]},
            '/api/profiles/active': {'active': PROFILE, 'current': PROFILE},
            '/api/dashboard/plugins': [],
            '/api/dashboard/themes': {'active': 'hermes', 'themes': []},
            '/api/dashboard/font': {'font': 'theme'},
            '/api/update/check': {'update_available': False, 'can_update_hermes': False},
            '/api/sessions/empty/count': {'count': 0},
        }
        if route in metadata and set(query) <= {'profile'}:
            if route == '/api/profiles':
                metadata[route]['profiles'][0]['skill_count'] = len(skill_catalog())
            return self._json(metadata[route])
        if route == '/api/auth/me' and not query:
            return self._json({'detail': 'No dashboard administrator session is exposed.'}, 401)
        if route == '/api/status' and set(query) <= {'profile'}:
            active = self._read(lambda db: 0 if db is None else db.execute(
                f'SELECT COUNT(*) FROM sessions s WHERE {SCOPE} AND s.ended_at IS NULL').fetchone()[0])
            return self._json({'active_sessions': active, 'auth_required': False,
                'can_update_hermes': False, 'config_path': '', 'config_version': 0,
                'env_path': '', 'gateway_exit_reason': None, 'gateway_health_url': None,
                'gateway_pid': None, 'gateway_platforms': {}, 'gateway_running': False,
                'gateway_state': None, 'gateway_updated_at': None, 'hermes_home': 'D&D game only',
                'latest_config_version': 0, 'release_date': self.release_date, 'version': self.version})
        if route == '/api/sessions/stats' and set(query) <= {'profile'}:
            return self._json(self._read(self._stats))
        filter_keys = {'profile', 'source', 'sources', 'exclude_sources'}
        if route == '/api/sessions' and set(query) <= filter_keys | {'limit', 'offset', 'order'}:
            limit = max(1, min(100, int(query.get('limit', ['20'])[0])))
            offset = max(0, min(100000, int(query.get('offset', ['0'])[0])))
            where, args = self._where(query)
            def sessions(db):
                total = 0 if db is None else db.execute(f'SELECT COUNT(*) FROM sessions s WHERE {where}', args).fetchone()[0]
                return {'sessions': self._rows(db, where, args, limit, offset,
                            query.get('order', ['created'])[0] == 'recent'),
                        'total': total, 'limit': limit, 'offset': offset}
            return self._json(self._read(sessions))
        if route == '/api/sessions/search' and set(query) <= filter_keys | {'q'}:
            needle = query.get('q', [''])[0][:200].strip()
            if not needle:
                return self._json({'results': []})
            where, args = self._where(query)
            where += " AND EXISTS (SELECT 1 FROM messages m WHERE m.session_id=s.id AND m.role IN ('user','assistant') AND m.content LIKE ?)"
            args.append('%' + needle + '%')
            rows = self._read(lambda db: self._rows(db, where, args))
            return self._json({'results': [dict(row, session_id=row['id'],
                              snippet=row['preview'] or '', role='user',
                              session_started=row['started_at']) for row in rows]})
        match = re.fullmatch(r'/api/sessions/(dnd-[0-9a-f]{32})(/messages)?', route)
        if match and set(query) <= {'profile'}:
            session_id = match[1]
            def detail(db):
                rows = self._rows(db, SCOPE + ' AND s.id=?', [session_id], 1)
                if not rows:
                    return self._json({'detail': 'Game request not found.'}, 404)
                if not match[2]:
                    return self._json(rows[0])
                messages = db.execute('''SELECT role, substr(content,1,?), timestamp
                    FROM messages WHERE session_id=? AND role IN ('user','assistant')
                    ORDER BY id LIMIT ?''', [MAX_CONTENT, session_id, MAX_MESSAGES]).fetchall()
                return self._json({'session_id': session_id, 'messages': [
                    {'role': row[0], 'content': row[1], 'timestamp': row[2]} for row in messages]})
            return self._read(detail)
        return self._denied()
