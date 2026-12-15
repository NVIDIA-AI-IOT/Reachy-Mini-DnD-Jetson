# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from hermes.dashboard import HermesDashboard, VIEWER_BUILD


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dnd-dashboard-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.installation = self.root / 'hermes-install'
        self.dist = self.installation / 'hermes_cli/web_dist'
        (self.dist / 'assets').mkdir(parents=True)
        (self.installation / 'hermes_cli/__init__.py').write_text('__version__ = "0.20.0"\n')
        (self.dist / 'index.html').write_text('<html><head><script type="module" src="/assets/main.js"></script><link href="/assets/main.css"></head><body>Original Hermes</body></html>')
        (self.dist / 'assets/main.js').write_text('/* native Hermes bundle */')
        (self.dist / 'assets/main.css').write_text('@font-face{src:url(/assets/font.woff2)}')
        self.db_path = self.root / 'runtime/hermes/state.db'
        self.db_path.parent.mkdir(parents=True)
        (self.dist / 'reachy-game-viewer.json').write_text(json.dumps(VIEWER_BUILD))
        self.viewer = HermesDashboard(self.installation, self.db_path, model_id='nemotron-3.5-bolt-e4b-q4km')
        self.session_id = 'dnd-' + 'a' * 32

    def create_history(self):
        db = sqlite3.connect(self.db_path)
        db.executescript('''
            CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, model TEXT,
                title TEXT, started_at REAL, ended_at REAL, message_count INTEGER,
                tool_call_count INTEGER, input_tokens INTEGER, output_tokens INTEGER,
                system_prompt TEXT, model_config TEXT);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,
                content TEXT, timestamp REAL);
        ''')
        rows = [(self.session_id, 'cli', 'nemotron-3.5-bolt-e4b-q4km', 'Gate · Adi', 10, 11, 2, 0, 40, 15, 'SECRET SYSTEM', 'SECRET CONFIG'),
                ('personal-session', 'cli', 'private-model', 'PRIVATE SESSION', 10, 11, 1, 0, 0, 0, '', ''),
                ('dnd-' + 'b' * 32, 'telegram', 'other-model', 'OTHER SOURCE', 10, 11, 1, 0, 0, 0, '', ''),
                ('dnd-invalid', 'cli', 'bad-model', 'INVALID ID', 10, 11, 1, 0, 0, 0, '', '')]
        db.executemany('INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', rows)
        db.executemany('INSERT INTO messages VALUES (?,?,?,?,?)', [
            (1, self.session_id, 'user', '{"message":"Can I pick the lock?"}', 10),
            (2, self.session_id, 'assistant', '{"kind":"reply","text":"You can try."}', 11),
            (3, 'personal-session', 'user', 'PRIVATE MESSAGE', 10),
            (4, self.session_id, 'system', 'SECRET SYSTEM MESSAGE', 10)])
        db.commit()
        db.close()

    def response_json(self, path, expected=200, method='GET'):
        status, content_type, body = self.viewer.handle(path, method)
        self.assertEqual(status, expected, (path, body))
        self.assertTrue(content_type.startswith('application/json'))
        return json.loads(body)

    def test_original_assets_and_prefix_bootstrap(self):
        status, kind, body = self.viewer.handle('/hermes/sessions')
        self.assertEqual(status, 200)
        self.assertIn(b'Original Hermes', body)
        self.assertIn(b'src="/hermes/assets/main.js"', body)
        self.assertIn(b'src="/hermes/viewer-config.js"', body)
        self.assertNotIn(b'<script>', body)
        self.assertEqual(self.viewer.handle('/hermes/assets/main.js')[2], b'/* native Hermes bundle */')
        self.assertIn(b'url(/hermes/assets/font.woff2)', self.viewer.handle('/hermes/assets/main.css')[2])
        self.assertIn(b'__HERMES_DASHBOARD_EMBEDDED_CHAT__ = false', self.viewer.handle('/hermes/viewer-config.js')[2])


    def test_vite_preload_urls_stay_inside_the_viewer_prefix(self):
        (self.dist / 'assets/preload.js').write_text(
            'const map=["assets/SessionsPage-123.js",`assets/vendor-456.js`];'
            'import("./SessionsPage-123.js");')
        result = self.viewer.handle('/hermes/assets/preload.js')[2]
        self.assertIn(b'"hermes/assets/SessionsPage-123.js"', result)
        self.assertIn(b'`hermes/assets/vendor-456.js`', result)
        self.assertIn(b'import("./SessionsPage-123.js")', result)

    def test_missing_bundle_is_clear_without_reading_other_installations(self):
        (self.dist / 'index.html').unlink()
        self.assertFalse(self.viewer.status()['available'])
        self.response_json('/hermes/sessions', 503)

    def test_missing_database_returns_empty_without_creating_it(self):
        self.assertTrue(self.viewer.status()['available'])
        self.assertEqual(self.response_json('/hermes/api/sessions')['sessions'], [])
        self.assertEqual(self.response_json('/hermes/api/sessions/stats')['total'], 0)
        self.assertEqual(self.response_json('/hermes/api/status')['active_sessions'], 0)
        self.assertFalse(self.db_path.exists())

    def test_existing_database_without_history_schema_is_empty(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute('CREATE TABLE async_delegations (id TEXT)')
        self.assertEqual(self.response_json('/hermes/api/sessions')['sessions'], [])
        with sqlite3.connect(self.db_path) as db:
            self.assertEqual(db.execute('SELECT name FROM sqlite_master').fetchall(), [('async_delegations',)])

    def test_only_game_ids_and_sources_are_visible(self):
        self.create_history()
        listing = self.response_json('/hermes/api/sessions?limit=50&sources=cli,telegram&order=recent')
        self.assertEqual(listing['total'], 1)
        self.assertEqual([row['id'] for row in listing['sessions']], [self.session_id])
        self.assertEqual(listing['sessions'][0]['model'], 'nemotron-3.5-bolt-e4b-q4km')
        self.assertEqual(listing['sessions'][0]['input_tokens'], 40)
        self.assertEqual(self.response_json('/hermes/api/sessions?exclude_sources=cli')['total'], 0)
        self.assertEqual(self.response_json('/hermes/api/sessions/stats')['messages'], 2)

    def test_request_detail_and_search_cannot_expose_hidden_metadata(self):
        self.create_history()
        row = self.response_json('/hermes/api/sessions/' + self.session_id)
        self.assertNotIn('system_prompt', row)
        self.assertNotIn('model_config', row)
        messages = self.response_json('/hermes/api/sessions/' + self.session_id + '/messages')
        self.assertEqual([msg['role'] for msg in messages['messages']], ['user', 'assistant'])
        self.assertNotIn('SECRET', json.dumps(messages))
        result = self.response_json('/hermes/api/sessions/search?q=lock')['results']
        self.assertEqual(result[0]['session_id'], self.session_id)
        self.assertEqual(self.response_json('/hermes/api/sessions/search?q=PRIVATE')['results'], [])
        self.assertEqual(self.response_json('/hermes/api/sessions/search?q=SECRET')['results'], [])
        self.response_json('/hermes/api/sessions/personal-session/messages', 403)
        self.response_json('/hermes/api/sessions/dnd-' + 'c' * 32 + '/messages', 404)

    def test_read_scope_rejects_different_profiles_and_duplicate_parameters(self):
        for path in ('/hermes/api/sessions?profile=default',
                     '/hermes/api/sessions?profile=../../.hermes',
                     '/hermes/api/sessions?profile=%2fhome%2fjetson',
                     '/hermes/api/sessions?profile=game&profile=default',
                     '/hermes/api/sessions?db=/tmp/private.db',
                     '/hermes/api/status?full=true'):
            with self.subTest(path=path):
                self.response_json(path, 403)
        self.response_json('/hermes/api/sessions?profile=game')

    def test_every_administrative_and_non_get_route_is_denied(self):
        for path in ('config', 'env', 'files', 'pty', 'ws', 'auth/ws-ticket',
                     'gateway/restart', 'sessions/prune', 'dashboard/plugins/rescan',
                     'model/info', 'profiles/game/soul', 'logs?file=gateway'):
            with self.subTest(path=path):
                self.response_json('/hermes/api/' + path, 403)
        for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'CONNECT', 'OPTIONS', 'HEAD'):
            self.response_json('/hermes/api/sessions', 403, method)
        # Known obsolete page bookmarks load the restricted router, which
        # redirects to Sessions. Their APIs still cannot be used.
        for page in ('config', 'chat', 'docs'):
            self.assertEqual(self.viewer.handle('/hermes/' + page)[0], 200)

    def test_traversal_and_encoded_paths_are_denied(self):
        for path in ('/hermes/../config', '/hermes/assets/../../secret.js',
                     '/hermes/%2e%2e/secret.js', '/hermes/assets/%252e%252e/secret.js',
                     '/hermes%2fapi/config', '/hermes/assets%2fmain.js',
                     '/hermes//assets/main.js', '/hermes/assets/./main.js',
                     '/hermes/assets/..\\secret.js', '/hermes/\x00sessions',
                     'http://elsewhere/hermes/sessions', '//elsewhere/hermes/sessions',
                     '/hermes/sessions#fragment', '/other/hermes/sessions'):
            with self.subTest(path=path):
                self.response_json(path, 403)

    def test_symlink_and_non_asset_files_are_never_served(self):
        secret = self.root / 'private.js'
        secret.write_text('DO NOT SERVE')
        (self.dist / 'assets/outside.js').symlink_to(secret)
        self.response_json('/hermes/assets/outside.js', 404)
        (self.dist / 'assets/private.env').write_text('SECRET')
        self.response_json('/hermes/assets/private.env', 403)
        (self.dist / 'arbitrary.js').write_text('SECRET')
        self.response_json('/hermes/arbitrary.js', 403)

    def test_history_requests_never_modify_database(self):
        self.create_history()
        before = hashlib.sha256(self.db_path.read_bytes()).digest()
        self.response_json('/hermes/api/sessions')
        self.response_json('/hermes/api/sessions/stats')
        self.response_json('/hermes/api/sessions/' + self.session_id + '/messages')
        self.response_json('/hermes/api/sessions/' + self.session_id, 403, 'DELETE')
        self.assertEqual(hashlib.sha256(self.db_path.read_bytes()).digest(), before)
        connection = self.viewer._connect()
        try:
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute('DELETE FROM sessions')
        finally:
            connection.close()

    def test_corrupt_database_does_not_expose_paths_or_exception(self):
        self.db_path.write_bytes(b'not sqlite')
        body = self.response_json('/hermes/api/sessions', 503)
        self.assertNotIn(str(self.db_path), json.dumps(body))
        self.assertNotIn('sqlite', json.dumps(body))

    def test_native_skills_page_lists_only_authored_gameplay_skills(self):
        listing = self.response_json('/hermes/api/skills?profile=game')
        self.assertEqual({item['name'] for item in listing}, {
            'dnd-respectful-play', 'dnd-conversation', 'dnd-action-rules', 'dnd-narration',
            'reachy-capabilities'})
        for item in listing:
            self.assertEqual(set(item), {'name', 'description', 'category', 'enabled'})
            self.assertTrue(item['enabled'])
            self.assertTrue(item['description'])
        profiles = self.response_json('/hermes/api/profiles')['profiles']
        self.assertEqual(profiles[0]['skill_count'], len(listing))
        # The native page waits for both of these requests before rendering.
        self.assertEqual(self.response_json('/hermes/api/tools/toolsets'), [])
        status, content_type, body = self.viewer.handle('/hermes/skills')
        self.assertEqual(status, 200)
        self.assertTrue(content_type.startswith('text/html'))
        self.assertIn(b'Original Hermes', body)

    def test_skill_catalog_does_not_enumerate_personal_hermes_home(self):
        personal = self.root / 'personal-hermes'
        skill = personal / 'skills/personal-secret/SKILL.md'
        skill.parent.mkdir(parents=True)
        skill.write_text('---\nname: personal-secret\ndescription: PRIVATE CONTENT\n---\n')
        with patch.dict('os.environ', {'HERMES_HOME': str(personal)}):
            listing = self.response_json('/hermes/api/skills')
            self.assertNotIn('personal-secret', json.dumps(listing))
            self.assertNotIn('PRIVATE CONTENT', json.dumps(listing))
            self.response_json('/hermes/api/skills/content?name=personal-secret', 404)

    def test_skill_content_uses_catalog_names_without_opening_caller_paths(self):
        listing = self.response_json('/hermes/api/skills')
        for item in listing:
            name = item['name']
            body = self.response_json('/hermes/api/skills/content?name=' + name)
            self.assertEqual(body['name'], name)
            self.assertTrue(body['content'].startswith('---'))
            self.assertIn('name: ' + name, body['content'])
            self.assertEqual(body['path'], f'hermes/skills/{name}/SKILL.md')
            self.assertFalse(Path(body['path']).is_absolute())
        with patch('hermes.dashboard.read_skill') as reader:
            for name in ('', 'personal-skill', '../.env', '%2fhome%2fjetson%2f.hermes',
                         'dnd-conversation/SKILL.md', 'dnd-conversation%00'):
                with self.subTest(name=name):
                    self.response_json('/hermes/api/skills/content?name=' + name, 404)
            reader.assert_not_called()

    def test_skill_reads_do_not_broaden_scope_or_enable_mutations(self):
        for route in ('/hermes/api/skills',
                      '/hermes/api/skills/content?name=dnd-conversation',
                      '/hermes/api/tools/toolsets'):
            for method in ('POST', 'PUT', 'PATCH', 'DELETE'):
                with self.subTest(route=route, method=method):
                    self.response_json(route, 403, method)
        for route in ('/hermes/api/skills?profile=default',
                      '/hermes/api/skills?path=/home/jetson/.hermes/skills',
                      '/hermes/api/skills/content?name=dnd-conversation&name=personal-skill',
                      '/hermes/api/skills/content?name=dnd-conversation&file=../.env',
                      '/hermes/api/skills/content?name=dnd-conversation&profile=default',
                      '/hermes/api/skills/toggle', '/hermes/api/skills/hub/search',
                      '/hermes/api/tools/toolsets?profile=default',
                      '/hermes/api/tools/toolsets/terminal/config'):
            with self.subTest(route=route):
                self.response_json(route, 403)

    def test_status_is_viewer_metadata_not_machine_configuration(self):
        result = self.response_json('/hermes/api/status')
        self.assertEqual(result['version'], '0.20.0')
        self.assertEqual(result['config_path'], '')
        self.assertEqual(result['env_path'], '')
        self.assertIsNone(result['gateway_pid'])
        self.assertFalse(result['can_update_hermes'])




class ViewerReadOnlyDataTests(unittest.TestCase):
    setUp = DashboardTests.setUp
    create_history = DashboardTests.create_history
    response_json = DashboardTests.response_json

    def test_old_unrestricted_bundle_is_not_advertised_or_served(self):
        marker = self.dist / 'reachy-game-viewer.json'
        for content in ('{}', 'not json', '{"version":999}'):
            marker.write_text(content)
            self.assertFalse(self.viewer.status()['available'])
            self.response_json('/hermes/sessions', 503)
        marker.unlink()
        self.assertFalse(self.viewer.status()['available'])
        self.response_json('/hermes/models', 503)

    def test_model_settings_are_actual_configuration_even_before_first_request(self):
        data = self.response_json('/hermes/api/model/auxiliary?profile=game')
        self.assertEqual(data, {'main': {'provider': 'Local llama.cpp', 'model': 'nemotron-3.5-bolt-e4b-q4km'}, 'tasks': []})
        self.assertEqual(self.response_json('/hermes/api/analytics/models?days=30')['models'], [])
        self.viewer.model_id = None
        self.viewer.provider = None
        self.assertEqual(self.response_json('/hermes/api/model/auxiliary')['main'], {'provider': '', 'model': ''})
        self.assertFalse(self.db_path.exists())

    def test_models_count_only_game_requests_in_selected_period(self):
        self.create_history()
        with patch('hermes.dashboard.time.time', return_value=100):
            data = self.response_json('/hermes/api/analytics/models?days=7')
        self.assertEqual(data['totals']['total_sessions'], 1)
        self.assertEqual(data['models'][0]['model'], 'nemotron-3.5-bolt-e4b-q4km')
        self.assertEqual(data['models'][0]['sessions'], 1)
        self.assertEqual(data['metrics_available'], ['sessions', 'last_used_at'])
        self.assertNotIn('private-model', json.dumps(data))
        with patch('hermes.dashboard.time.time', return_value=86400 * 8):
            self.assertEqual(self.response_json('/hermes/api/analytics/models?days=7')['models'], [])
        for query in ('days=365', 'days=garbage', 'days=7&file=private', 'profile=default'):
            self.response_json('/hermes/api/analytics/models?' + query, 403)

    def test_logs_are_scoped_metadata_not_raw_files_or_prompts(self):
        self.create_history()
        before = hashlib.sha256(self.db_path.read_bytes()).digest()
        data = self.response_json('/hermes/api/logs?file=agent&lines=100&level=INFO')
        self.assertEqual(data['source'], 'game_request_history')
        self.assertEqual(len(data['lines']), 1)
        self.assertIn(self.session_id, data['lines'][0])
        self.assertIn('elapsed=1.00s', data['lines'][0])
        self.assertIn('model=nemotron-3.5-bolt-e4b-q4km', data['lines'][0])
        for hidden in ('PRIVATE', 'SECRET', 'Can I pick', 'You can try', str(self.db_path)):
            self.assertNotIn(hidden, json.dumps(data))
        self.assertEqual(self.response_json('/hermes/api/logs?level=ERROR')['lines'], [])
        for query in ('file=gateway','file=../../etc/passwd','lines=501','lines=-1','component=tools','file=agent&path=/tmp/secret'):
            self.response_json('/hermes/api/logs?' + query, 403)
        self.response_json('/hermes/api/logs', 403, 'POST')
        self.assertEqual(hashlib.sha256(self.db_path.read_bytes()).digest(), before)

    def test_log_titles_cannot_inject_another_line(self):
        self.create_history()
        with sqlite3.connect(self.db_path) as db:
            db.execute('UPDATE sessions SET title=? WHERE id=?', ('Adi\n[ERROR] forged\x1b[31m', self.session_id))
        line = self.response_json('/hermes/api/logs')['lines'][0]
        self.assertNotIn('\n', line)
        self.assertNotIn('\x1b', line)


if __name__ == '__main__':
    unittest.main()
