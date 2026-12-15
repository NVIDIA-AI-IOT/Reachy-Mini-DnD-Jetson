#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read optional .env assignments as data, then run a command without a shell."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import sys

ROOT = Path(__file__).resolve().parents[1]


class ConfigError(ValueError):
    pass


def read_env(path):
    """Small, single-line DND_* configuration format; never expand or execute."""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f'{path}: cannot read configuration: {exc}') from exc
    result = {}
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('export '):
            line = line[7:].lstrip()
        key, separator, value = line.partition('=')
        key = key.strip()
        error = None
        if not separator or not re.fullmatch(r'DND_[A-Z0-9_]+', key):
            error = 'expected DND_NAME=value (only demo settings belong in .env)'
        else:
            try:
                lexer = shlex.shlex(value, posix=True)
                lexer.whitespace_split = True
                lexer.commenters = '#'
                parts = list(lexer)
                if len(parts) > 1:
                    error = 'quote values containing spaces'
                else:
                    parsed = parts[0] if parts else ''
                    if '\0' in parsed:
                        error = 'NUL characters are not allowed'
                    else:
                        result[key] = parsed
            except ValueError:
                error = 'unclosed quote; values must fit on one line'
        if error:
            raise ConfigError(f'{path}:{number}: {error}')
    return result


def load_environment(path=ROOT / '.env', environ=None):
    """Return a copy; values already exported by the caller take precedence."""
    existing = os.environ if environ is None else environ
    return {**read_env(path), **existing}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2 or argv[0] != '--exec':
        print('Usage: python3 scripts/config.py --exec COMMAND [ARG ...]', file=sys.stderr)
        return 2
    try:
        environment = load_environment()
        os.execvpe(argv[1], argv[1:], environment)
    except (ConfigError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
