#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Create a native Hermes password login without printing credentials or hashing them into Git."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets


def create_login(auth_file, login_file, username):
    if auth_file.exists() or login_file.exists():
        raise ValueError('Login files already exist; preserve them or explicitly choose new paths.')
    if not username or len(username) > 64 or any(ord(c) < 33 for c in username):
        raise ValueError('Choose a username of 1–64 characters without whitespace.')
    password = secrets.token_urlsafe(18)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    encoded = 'scrypt$16384$8$1$' + base64.b64encode(salt).decode() + '$' + base64.b64encode(digest).decode()
    for path in (auth_file, login_file):
        path.parent.mkdir(parents=True, exist_ok=True)
    auth = {'username': username, 'password_hash': encoded, 'secret': secrets.token_hex(32)}
    # Exclusive create prevents accidental credential rotation or clobbering.
    with os.fdopen(os.open(auth_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        json.dump(auth, stream)
        stream.write('\n')
    with os.fdopen(os.open(login_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        stream.write('Hermes dashboard — local operator login\n\nUsername: ' + username + '\nPassword: ' + password + '\n\nKeep this file on the operator host; do not copy it into the sandbox or commit it.\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--auth-file', type=Path, required=True)
    parser.add_argument('--login-file', type=Path, required=True)
    parser.add_argument('--username', default='demo')
    args = parser.parse_args()
    create_login(args.auth_file, args.login_file, args.username)
    print('Auth configuration saved to:', args.auth_file)
    print('Operator login saved privately to:', args.login_file)


if __name__ == '__main__':
    main()
