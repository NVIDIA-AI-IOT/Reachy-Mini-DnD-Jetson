#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run the game and native Hermes in one OpenShell sandbox, on separate ports."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from hermes.native_dashboard import configured_port


def dashboard_ready(port):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=.5)
    try:
        connection.request('GET', '/api/auth/providers')
        response = connection.getresponse()
        response.read(4096)
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def publish_status(path, port, process):
    value = {'port': port, 'pid': process.pid, 'checked_at': time.time(),
             'ready': process.poll() is None and dashboard_ready(port)}
    staging = path.with_suffix('.tmp')
    staging.write_text(json.dumps(value) + '\n')
    staging.replace(path)


def main():
    os.umask(0o077)
    port = configured_port(os.environ.get('DND_HERMES_DASHBOARD_PORT', '8793'))
    runtime = ROOT / 'runtime/hermes'
    runtime.mkdir(parents=True, exist_ok=True)
    marker = runtime / 'dashboard-status.json'
    marker.unlink(missing_ok=True)
    environment = dict(os.environ, DND_HERMES_DASHBOARD_PORT=str(port), HERMES_HOME=str(runtime))
    children = []
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    (runtime / 'logs').mkdir(exist_ok=True)
    try:
        with (runtime / 'logs/dashboard.log').open('a') as dashboard_log:
            dashboard = None
            game = subprocess.Popen([sys.executable, str(ROOT / 'app.py'), *sys.argv[1:]],
                                    env=environment, cwd=ROOT)
            children.append(game)
            # Credentials are provisioned into runtime after sandbox creation;
            # the public game never handles or returns the operator password.
            retry_at = 0.0
            while not stopping and game.poll() is None:
                if dashboard is not None and dashboard.poll() is not None:
                    children.remove(dashboard)
                    dashboard = None
                    marker.unlink(missing_ok=True)
                    retry_at = time.monotonic() + 10
                    print('Hermes dashboard stopped; retrying while the game stays available.', file=sys.stderr)
                if (dashboard is None and time.monotonic() >= retry_at
                        and (runtime / 'dashboard-auth.json').is_file()):
                    dashboard = subprocess.Popen([sys.executable, str(ROOT / 'hermes/scripts/run-dashboard.py')],
                                                 env=environment, cwd=runtime, stdout=dashboard_log,
                                                 stderr=subprocess.STDOUT)
                    children.append(dashboard)
                if dashboard is not None:
                    publish_status(marker, port, dashboard)
                time.sleep(2)
            if not stopping:
                print('The game process exited; stopping its dashboard.', file=sys.stderr)
                return 1
    finally:
        marker.unlink(missing_ok=True)
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
