# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Native dashboard startup contracts, without starting Hermes or a server."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('reachy_dashboard_bootstrap', ROOT / 'hermes/scripts/run-dashboard.py')
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)

try:
    import yaml
except ImportError:
    yaml = None


class ProfileTests(unittest.TestCase):
    def test_profile_cannot_use_operator_home_or_symlink(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(bootstrap, 'ROOT', Path(temporary)):
            expected = Path(temporary) / 'runtime/hermes'
            with patch.dict(os.environ, {'HERMES_HOME': str(expected)}):
                self.assertEqual(bootstrap._profile_home(), expected)
            with patch.dict(os.environ, {'HERMES_HOME': str(Path(temporary) / '.hermes')}):
                with self.assertRaises(ValueError):
                    bootstrap._profile_home()
            alternative = Path(temporary) / 'linked-profile'
            alternative.symlink_to(expected, target_is_directory=True)
            with patch.dict(os.environ, {'HERMES_HOME': str(alternative)}):
                with self.assertRaises(ValueError):
                    bootstrap._profile_home()

    def test_auth_uses_private_native_credentials(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
            home = Path(temporary)
            auth = home / 'dashboard-auth.json'
            record = {'username': 'operator', 'password_hash': 'scrypt$test-hash', 'secret': 'a' * 40}
            auth.write_text(json.dumps(record))
            auth.chmod(0o600)
            bootstrap._load_auth(home)
            for key, value in record.items():
                self.assertEqual(os.environ['HERMES_DASHBOARD_BASIC_AUTH_' + key.upper()], value)
            self.assertNotIn('HERMES_DASHBOARD_BASIC_AUTH_PASSWORD', os.environ)

    def test_auth_rejects_public_file_symlink_and_malformed_secrets(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            auth = home / 'dashboard-auth.json'
            record = {'username': 'operator', 'password_hash': 'scrypt$test-hash', 'secret': 'a' * 40}
            auth.write_text(json.dumps(record)); auth.chmod(0o644)
            with self.assertRaises(ValueError):
                bootstrap._load_auth(home)
            auth.chmod(0o600)
            for mutation in ({'password_hash': 'plaintext'}, {'secret': 'short'},
                             {'username': 'bad\nname'}, {'secret': None}, {'extra': 'unsupported'}):
                with self.subTest(mutation=list(mutation)):
                    auth.write_text(json.dumps({**record, **mutation}))
                    with self.assertRaises(ValueError):
                        bootstrap._load_auth(home)
            auth.unlink()
            target = home / 'other.json'; target.write_text(json.dumps(record)); target.chmod(0o600)
            auth.symlink_to(target)
            with self.assertRaises(ValueError):
                bootstrap._load_auth(home)

    @unittest.skipUnless(yaml, 'Hermes dashboard runtime provides PyYAML')
    def test_seeding_preserves_operator_configuration_and_skills(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            bootstrap._seed_profile(home, 'nemotron', 'http://bridge/v1')
            config = yaml.safe_load((home / 'config.yaml').read_text())
            self.assertEqual(config['model']['context_length'], 4096)
            self.assertEqual(config['model']['max_tokens'], 256)
            self.assertEqual(config['model']['api_key'], '${DND_BRIDGE_TOKEN}')
            self.assertEqual(config['platform_toolsets']['cli'], [])
            self.assertFalse(config['dashboard']['turn_isolation'])
            self.assertEqual(len(list((home / 'skills').glob('*/SKILL.md'))), 5)
            self.assertTrue((home / 'skills/dnd-respectful-play/SKILL.md').is_file())
            self.assertEqual((home / 'config.yaml').stat().st_mode & 0o777, 0o600)
            config['model']['default'] = 'operator-model'
            config['dashboard']['theme'] = 'operator-theme'
            (home / 'config.yaml').write_text(yaml.safe_dump(config))
            skill = home / 'skills/dnd-conversation/SKILL.md'
            skill.write_text('operator skill')
            bootstrap._seed_profile(home, 'nemotron', 'http://bridge/v1')
            self.assertEqual(yaml.safe_load((home / 'config.yaml').read_text()), config)
            self.assertEqual(skill.read_text(), 'operator skill')

    @unittest.skipUnless(yaml, 'Hermes dashboard runtime provides PyYAML')
    def test_seeding_fills_only_missing_values_and_rejects_bad_yaml(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            target = home / 'config.yaml'
            target.write_text('dashboard:\n  theme: custom\n')
            bootstrap._seed_profile(home, 'nemotron', 'http://bridge/v1')
            config = yaml.safe_load(target.read_text())
            self.assertEqual(config['dashboard']['theme'], 'custom')
            self.assertEqual(config['model']['default'], 'nemotron')
            target.write_text('secret: [malformed')
            with self.assertRaisesRegex(ValueError, 'not valid YAML'):
                bootstrap._seed_profile(home, 'nemotron', 'http://bridge/v1')


class RuntimeCompatibilityTests(unittest.TestCase):
    def test_only_configured_bridge_model_gets_bounded_text_runtime(self):
        calls = []
        def original(agent, *args, **kwargs):
            calls.append(kwargs)
            agent.tools = []
        native = types.ModuleType('agent.agent_init')
        native.init_agent = original
        native.MINIMUM_CONTEXT_LENGTH = 65536
        package = types.ModuleType('agent')
        package.agent_init = native
        with patch.dict(sys.modules, {'agent': package, 'agent.agent_init': native}):
            bootstrap._install_local_model_compat('nemotron', 'http://bridge/v1')
            wrapper = native.init_agent
            bootstrap._install_local_model_compat('nemotron', 'http://bridge/v1')
            self.assertIs(native.init_agent, wrapper)
            agent = types.SimpleNamespace()
            native.init_agent(agent, model='nemotron', base_url='http://bridge/v1/',
                              enabled_toolsets=['terminal'], request_overrides={'temperature': 0.2})
            self.assertEqual(native.MINIMUM_CONTEXT_LENGTH, 4096)
            self.assertEqual(calls[-1]['enabled_toolsets'], [])
            self.assertEqual(calls[-1]['max_tokens'], 256)
            self.assertEqual(calls[-1]['max_iterations'], 1)
            self.assertEqual(calls[-1]['request_overrides']['temperature'], 0.2)
            self.assertEqual(calls[-1]['request_overrides']['extra_body']['chat_template_kwargs'], {'enable_thinking': False})
            self.assertTrue(calls[-1]['skip_memory'])
            self.assertTrue(calls[-1]['skip_background_review'])
            self.assertTrue(agent._disable_streaming)
            other = types.SimpleNamespace()
            native.init_agent(other, model='other', base_url='https://other/v1', enabled_toolsets=['terminal'])
            self.assertEqual(calls[-1]['enabled_toolsets'], ['terminal'])
            self.assertNotIn('max_tokens', calls[-1])
            self.assertFalse(hasattr(other, '_disable_streaming'))

    def test_unexpected_tools_fail_closed(self):
        native = types.ModuleType('agent.agent_init')
        def original(agent, **kwargs):
            agent.tools = ['unexpected']
        native.init_agent = original
        package = types.ModuleType('agent'); package.agent_init = native
        closed = []
        with patch.dict(sys.modules, {'agent': package, 'agent.agent_init': native}):
            bootstrap._install_local_model_compat('nemotron', 'http://bridge/v1')
            agent = types.SimpleNamespace(close=lambda: closed.append(True))
            with self.assertRaisesRegex(RuntimeError, 'empty toolset'):
                native.init_agent(agent, model='nemotron', base_url='http://bridge/v1')
            self.assertEqual(closed, [True])


if __name__ == '__main__':
    unittest.main()
