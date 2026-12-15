#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Launch the original Hermes dashboard for this game's isolated profile.

The native frontend, routes, authentication and session persistence are retained.
Only the local text-model runtime is adapted to the real 4K, non-streaming,
no-tool host bridge. This process never imports the game table or robot SDK.
"""
from __future__ import annotations

import copy
import functools
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
LOCAL_CONTEXT = 4096
LOCAL_OUTPUT = 256


def _profile_home() -> Path:
    supplied = os.environ.get('HERMES_HOME', '')
    expected = ROOT / 'runtime/hermes'
    if not supplied or Path(supplied).is_symlink() or Path(supplied).resolve() != expected.resolve():
        raise ValueError('Set HERMES_HOME to this project’s runtime/hermes directory.')
    if expected.is_symlink() or expected.parent.is_symlink():
        raise ValueError('The game profile must not be a symlink.')
    expected.mkdir(parents=True, exist_ok=True, mode=0o700)
    return expected


def _load_auth(home: Path) -> None:
    path = home / 'dashboard-auth.json'
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077 or metadata.st_size > 8192:
        raise ValueError('dashboard-auth.json must be a private regular file (mode 0600).')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or set(data) != {'username', 'password_hash', 'secret'}:
        raise ValueError('dashboard-auth.json has an unsupported credential format.')
    if (not all(isinstance(value, str) and value.strip() for value in data.values())
            or not data['password_hash'].startswith('scrypt$')
            or len(data['secret']) < 32 or len(data['username']) > 128
            or any(ord(character) < 32 for value in data.values() for character in value)):
        raise ValueError('dashboard-auth.json contains invalid dashboard credentials.')
    # The native password provider owns verification, sessions and WS tickets.
    for key in ('username', 'password_hash', 'secret'):
        os.environ['HERMES_DASHBOARD_BASIC_AUTH_' + key.upper()] = data[key]


def _add_missing(values: dict, defaults: dict) -> bool:
    changed = False
    for key, default in defaults.items():
        if key not in values:
            values[key] = copy.deepcopy(default)
            changed = True
        elif isinstance(values[key], dict) and isinstance(default, dict):
            changed = _add_missing(values[key], default) or changed
    return changed


def _seed_profile(home: Path, model: str, model_url: str) -> None:
    import yaml

    defaults = {
        'model': {'default': model, 'provider': 'custom', 'base_url': model_url,
                  'api_key': '${DND_BRIDGE_TOKEN}', 'context_length': LOCAL_CONTEXT,
                  'max_tokens': LOCAL_OUTPUT},
        'agent': {'max_turns': 1, 'reasoning_effort': 'none', 'environment_probe': False,
                  'system_prompt': ('You are Hermes, the assistant behind the Reachy D&D demo. '
                      'Answer briefly. This dashboard chat is separate from the adventure: '
                      'it cannot roll dice, move heroes, change game state, speak through Reachy, '
                      f'or control hardware. The game uses {model} on Jetson Orin Nano. '
                      'Do not claim tools or actions that are unavailable.')},
        'display': {'streaming': False},
        'platform_toolsets': {'cli': [], 'tui': [], 'desktop': []},
        'memory': {'memory_enabled': False, 'user_profile_enabled': False},
        'dashboard': {'turn_isolation': False},
    }
    target = home / 'config.yaml'
    if target.is_symlink():
        raise ValueError('The game profile config must not be a symlink.')
    if target.exists():
        if target.stat().st_size > 262144:
            raise ValueError('The game profile config is too large.')
        try:
            config = yaml.safe_load(target.read_text(encoding='utf-8')) or {}
        except yaml.YAMLError:
            raise ValueError('The game profile config is not valid YAML.') from None
        if not isinstance(config, dict):
            raise ValueError('The game profile config must be a mapping.')
    else:
        config = {}
    if _add_missing(config, defaults):
        descriptor, temporary = tempfile.mkstemp(prefix='.dashboard-config-', dir=home)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                yaml.safe_dump(config, output, sort_keys=False, allow_unicode=True)
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)
    # Existing authored/operator skill edits are retained. The game worker still
    # loads its own trusted documents for authoritative gameplay decisions.
    skills = home / 'skills'
    if skills.is_symlink():
        raise ValueError('The game profile skills directory must not be a symlink.')
    for source in sorted((ROOT / 'hermes/skills').glob('*/SKILL.md')):
        directory = skills / source.parent.name
        if directory.is_symlink():
            raise ValueError('A game profile skill directory must not be a symlink.')
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / 'SKILL.md'
        if destination.is_symlink():
            raise ValueError('A game profile skill must not be a symlink.')
        try:
            with destination.open('x', encoding='utf-8') as output:
                output.write(source.read_text(encoding='utf-8'))
        except FileExistsError:
            pass


def _install_local_model_compat(model: str, model_url: str) -> None:
    """Adapt only this exact bridge/model; keep the native agent and history."""
    from agent import agent_init

    original = agent_init.init_agent
    if getattr(original, '_reachy_local_chat', False):
        return
    # Upstream's generic 64K floor targets tool workflows. This deployment has
    # no model tools and a verified 4096-token server; never advertise 64K.
    agent_init.MINIMUM_CONTEXT_LENGTH = LOCAL_CONTEXT

    @functools.wraps(original)
    def initialize(agent, *args, **kwargs):
        local = (kwargs.get('model') == model
                 and str(kwargs.get('base_url') or '').rstrip('/') == model_url.rstrip('/'))
        if local:
            kwargs = dict(kwargs)
            # The pinned TUI treats an empty configured tool list as its default
            # toolset. Pass the empty list directly to the actual AIAgent instead.
            kwargs.update(enabled_toolsets=[], disabled_toolsets=None,
                          max_tokens=LOCAL_OUTPUT, max_iterations=1,
                          api_mode='chat_completions',
                          reasoning_config={'enabled': False, 'effort': 'none'},
                          skip_context_files=True, load_soul_identity=False,
                          skip_memory=True, skip_background_review=True)
            overrides = dict(kwargs.get('request_overrides') or {})
            extra = dict(overrides.get('extra_body') or {})
            extra['chat_template_kwargs'] = {'enable_thinking': False}
            overrides['extra_body'] = extra
            kwargs['request_overrides'] = overrides
        original(agent, *args, **kwargs)
        if local:
            # display.streaming only controls rendering. The agent transport
            # otherwise streams even without any stream callbacks.
            agent._disable_streaming = True
            if agent.tools:
                agent.close()
                raise RuntimeError('The local dashboard model requires an empty toolset.')

    initialize._reachy_local_chat = True
    agent_init.init_agent = initialize


def main() -> None:
    home = _profile_home()
    _load_auth(home)
    hermes = Path(os.environ['DND_HERMES_DIR']).resolve()
    if not (hermes / 'hermes_cli/main.py').is_file():
        raise ValueError('DND_HERMES_DIR must point to the pinned Hermes checkout.')
    model = os.environ.get('DND_MODEL_NAME', 'nemotron-3.5-bolt-e4b-q4km')
    model_url = os.environ.get('DND_MODEL_URL', 'http://host.openshell.internal:8792/v1').rstrip('/')
    if os.environ.get('DND_ISOLATION') != 'openshell' or model_url != 'http://host.openshell.internal:8792/v1':
        raise ValueError('The administrative dashboard must use the OpenShell game model bridge.')
    token = os.environ.get('DND_BRIDGE_TOKEN', '')
    if not 32 <= len(token) <= 512 or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError('The dashboard requires the OpenShell bridge credential placeholder.')
    port = int(os.environ.get('DND_HERMES_DASHBOARD_PORT', '8793'))
    if not 1024 <= port <= 65535 or port == 8790:
        raise ValueError('Choose a distinct unprivileged dashboard port.')
    _seed_profile(home, model, model_url)
    sys.path.insert(0, str(hermes))
    _install_local_model_compat(model, model_url)
    # Use the native CLI lifecycle so bundled auth providers are registered and
    # the normal startup checks and websocket gateway remain in place.
    from hermes_cli.main import main as hermes_main
    sys.argv = ['hermes', 'dashboard', '--host', '0.0.0.0', '--port', str(port),
                '--no-open', '--skip-build', '--isolated']
    hermes_main()


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, OSError) as error:
        # Error text is authored above or a filesystem failure; credentials and
        # upstream responses are never included in the startup diagnostic.
        print('Hermes dashboard startup failed: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
