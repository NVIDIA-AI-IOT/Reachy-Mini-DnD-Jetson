#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Operator-only native OpenShell log collector. Does not start a gateway.

Run on the trusted host, with its dedicated OpenShell CLI configuration. Set
DND_OPENSHELL_LOG_PATH to OUTPUT in the trusted host bridge service. The bridge
serves sanitized snapshots through GET /observer/policy. The sandbox receives
no host mounts, CLI configuration, raw logs, or Docker socket.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from guardrails.observer import (MAX_EVENTS, MAX_HEALTH_CHECKS, WINDOW_SECONDS,
                                 native_events, project_policy, sanitize_lines)

MAX_RAW_BYTES = 524288
MAX_POLICY_BYTES = 32768
DEADLINE = 5


def _read_cli(cli: str, arguments: list[str], limit: int):
    """Bound duration and bytes before parsing any trusted-host CLI output."""
    process = None
    try:
        process = subprocess.Popen(
            [cli, *arguments], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={**os.environ, 'NO_COLOR': '1'},
        )
        deadline = time.monotonic() + DEADLINE
        raw = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    return None
                chunk = os.read(process.stdout.fileno(), min(8192, limit + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > limit:
                    return None
        if process.wait(timeout=max(.01, deadline - time.monotonic())) != 0:
            return None
        return bytes(raw)
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
            if process.stdout is not None:
                process.stdout.close()


def _parse_policy(raw):
    # YAML is needed only by the operator collector. No arbitrary policy text is
    # returned to the bridge. Reject aliases, tags, duplicate keys and deep input.
    try:
        import yaml

        class UniqueLoader(yaml.SafeLoader):
            def construct_mapping(self, node, deep=False):
                mapping = {}
                for key_node, value_node in node.value:
                    key = self.construct_object(key_node, deep=deep)
                    if key in mapping:
                        raise ValueError('Duplicate policy key')
                    mapping[key] = self.construct_object(value_node, deep=deep)
                return mapping

        text = raw.decode('utf-8')
        for token in yaml.scan(text):
            if isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)):
                return {'status': 'unsupported', 'checked_at': time.time()}
        value = yaml.load(text, Loader=UniqueLoader)
        return project_policy(value)
    except ImportError:
        return {'status': 'unavailable'}
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError, yaml.YAMLError):
        return {'status': 'unsupported', 'checked_at': time.time()}


class ObservationWindow:
    """Keep a bounded rolling window; polling never increments lifetime counters.

    Native L7 records are deduplicated by timestamp and request fields. Separate
    health storage ensures frequent polling cannot evict a previous denial.
    Counts describe retained observations, not an exhaustive request audit.
    """
    def __init__(self):
        self.events = {}
        self.health = {}
        self.observed_since = None

    @staticmethod
    def key(event):
        return (event['timestamp'], event['method'], event['path'], event['action'])

    def update(self, lines, now):
        incoming = native_events(lines, now)
        if self.observed_since is None:
            self.observed_since = min([now, *(event['timestamp'] for event in incoming)])
        self.observed_since = max(now - WINDOW_SECONDS, self.observed_since)
        for event in incoming:
            target = self.health if event['kind'] == 'health' and event['action'] == 'ALLOWED' else self.events
            target[self.key(event)] = event
        for target, limit in ((self.events, MAX_EVENTS), (self.health, MAX_HEALTH_CHECKS)):
            remaining = sorted((event for event in target.values()
                                if now - WINDOW_SECONDS <= event['timestamp'] <= now + 5),
                               key=lambda event: event['timestamp'])[-limit:]
            target.clear()
            target.update((self.key(event), event) for event in remaining)

    def activity(self):
        return {'health_checks': len(self.health), 'window_seconds': WINDOW_SECONDS,
                'observed_since': self.observed_since}


def collect_once(cli: str, window=None) -> dict:
    """Read only the fixed sandbox's live policy and logs, never browser input."""
    window = ObservationWindow() if window is None else window
    # The active gateway export can differ from the repository template. No
    # fallback to that template is allowed when the gateway is unavailable.
    policy_raw = _read_cli(cli, ['sandbox', 'get', 'reachy-dnd', '--policy-only'], MAX_POLICY_BYTES)
    policy = {'status': 'unavailable'} if policy_raw is None else _parse_policy(policy_raw)
    raw = _read_cli(cli, ['logs', 'reachy-dnd', '--source', 'sandbox', '--since', '2m', '-n', '2000'],
                    MAX_RAW_BYTES)
    now = time.time()
    lines = [] if raw is None else raw.decode('utf-8', errors='replace').splitlines()
    window.update(lines, now)
    return {'version': 2, 'status': 'available' if raw is not None else 'unavailable',
            'captured_at': now, 'lines': sanitize_lines(lines), 'policy': policy,
            'events': list(window.events.values()), 'activity': window.activity()}


def write_snapshot(path: Path, value: dict):
    """Publish one atomic, world-readable sanitized snapshot, never raw logs."""
    descriptor, temporary = tempfile.mkstemp(prefix='.openshell-log-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(value, stream, ensure_ascii=True, separators=(',', ':'))
            stream.write('\n')
            stream.flush()
            os.fchmod(stream.fileno(), 0o444)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--openshell', required=True, type=Path, help='Absolute path to the trusted host OpenShell CLI')
    parser.add_argument('--output', required=True, type=Path, help='Absolute snapshot path in a dedicated existing directory')
    parser.add_argument('--once', action='store_true', help='Publish one snapshot and exit')
    args = parser.parse_args()
    if not args.openshell.is_absolute() or not args.output.is_absolute():
        parser.error('CLI and output paths must be absolute.')
    if not args.openshell.is_file() or not os.access(args.openshell, os.X_OK):
        parser.error('The trusted OpenShell CLI must be executable.')
    if not args.output.parent.is_dir():
        parser.error('Create the dedicated output directory first.')
    window = ObservationWindow()
    try:
        while True:
            write_snapshot(args.output, collect_once(str(args.openshell), window))
            if args.once:
                return
            time.sleep(5)
    except KeyboardInterrupt:
        # A stopped collector must not leave a fresh-looking live snapshot.
        write_snapshot(args.output, {'version': 1, 'status': 'unavailable',
                                     'captured_at': time.time(), 'lines': []})


if __name__ == '__main__':
    main()
