# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

from hermes.native_dashboard import NativeHermesDashboard, configured_port, game_csp

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('login_setup', ROOT / 'hermes/scripts/setup-dashboard-login.py')
login = importlib.util.module_from_spec(spec)
spec.loader.exec_module(login)


class NativeDashboardTests(unittest.TestCase):
    def test_port_and_origin_are_bounded(self):
        self.assertIsNone(configured_port(''))
        self.assertEqual(configured_port('8793'), 8793)
        for value in ('0', '65536', '-1', 'http://other:8793', '8793; script-src *', '１２３'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                configured_port(value)
        for host in ('192.0.2.10:8790', 'localhost:8790', '[::1]:8790'):
            result = game_csp(host, 8793)
            self.assertIn('frame-src', result)
            self.assertNotIn(':8790', result)
        for host in ('localhost; script-src *', 'evil.test/thing', 'host\r\nInjection: yes'):
            self.assertNotIn('frame-src', game_csp(host, 8793))
        self.assertNotIn('frame-src', game_csp('localhost:8790', None))

    def test_native_status_requires_fresh_living_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            native = NativeHermesDashboard(path, 8793)
            self.assertFalse(native.status()['available'])
            marker = {'checked_at': time.time(), 'port': 8793, 'pid': os.getpid(), 'ready': True}
            (path / 'dashboard-status.json').write_text(json.dumps(marker))
            state = native.status()
            self.assertTrue(state['available'])
            self.assertTrue(state['authentication_required'])
            self.assertEqual(state['mode'], 'native')
            for changes in ({'port': 8081}, {'ready': False}, {'pid': 1}, {'checked_at': time.time()-16}, {'checked_at': time.time()+20}):
                (path / 'dashboard-status.json').write_text(json.dumps({**marker, **changes}))
                self.assertFalse(native.status()['available'], changes)
            self.assertEqual(native.handle('/hermes/api/env')[0], 403)
            self.assertEqual(native.handle('/hermes/api/config', 'POST')[0], 403)

    def test_private_login_files_do_not_rotate_existing_credentials(self):
        with tempfile.TemporaryDirectory() as folder:
            auth, credentials = Path(folder)/'auth.json', Path(folder)/'login.txt'
            login.create_login(auth, credentials, 'demo')
            data = json.loads(auth.read_text())
            self.assertEqual(data['username'], 'demo')
            self.assertTrue(data['password_hash'].startswith('scrypt$16384$'))
            self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
            self.assertEqual(credentials.stat().st_mode & 0o777, 0o600)
            password = next(line[10:] for line in credentials.read_text().splitlines() if line.startswith('Password: '))
            self.assertNotIn(password, auth.read_text())
            before = auth.read_bytes()
            with self.assertRaises(ValueError):
                login.create_login(auth, credentials, 'demo')
            self.assertEqual(auth.read_bytes(), before)
