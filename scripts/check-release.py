#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check source-release metadata and tracked-file boundaries without network access.

This bounded checklist is not release approval, a secret/content scanner, a license
compatibility opinion, or a complete dependency/artifact SBOM. It reads current
working-tree bytes for Git-tracked files; staged bytes and history are not scanned.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


REQUIRED_DOCUMENTS = (
    'LICENSE', 'NOTICE', 'CONTRIBUTING.md', 'SECURITY.md',
    'THIRD-PARTY-NOTICES.md', 'REUSE.toml',
    'docs/source-licensing.md', 'docs/releasing.md',
    'LICENSES/Apache-2.0.txt', 'LICENSES/MIT.txt', 'LICENSES/ISC.txt',
    'LICENSES/CC-BY-SA-4.0.txt', 'LICENSES/LicenseRef-DCO-1.1-Document.txt',
)
# Preserve the upstream schema and generated headers. A new file in this
# directory is not automatically exempt. Attribution is mapped in REUSE.toml.
IMPORTED_OR_GENERATED = frozenset({
    'missions/proto/supervisor_middleware.proto',
    'missions/proto/supervisor_middleware_pb2.py',
    'missions/proto/supervisor_middleware_pb2_grpc.py',
})
MIXED_LICENSE_FILES = {
    'hermes/scripts/prepare-native-dashboard.py': 'Apache-2.0 AND MIT',
    'hermes/scripts/prepare-dashboard-viewer.py': 'Apache-2.0 AND MIT',
    'speech/onnx_synthesis.py': 'Apache-2.0 AND MIT AND ISC',
}
SOURCE_SUFFIXES = (
    '.py', '.sh', '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx',
    '.css', '.html', '.yaml', '.yml', '.yaml.template', '.yml.template',
    '.proto', '.toml',
)
PRIVATE_ROOT_DIRECTORIES = frozenset({
    'runtime', 'models', 'voices', '.venv', '.venv-speech', '.venv-speech-phonemizer',
    'venv', 'node_modules', '.codex',
})
PRIVATE_FILENAMES = frozenset({
    'private.env', 'dashboard-login.txt', 'dashboard-auth.json',
})
# These are model/recording/key artifacts, not source or documentation. File
# contents are deliberately not inspected, so synthetic secret strings and
# ordinary JSON/text fixtures remain valid.
EXCLUDED_ARTIFACT_SUFFIXES = (
    '.gguf', '.onnx', '.safetensors', '.pt', '.pth', '.engine',
    '.wav', '.mp3', '.ogg', '.pem', '.key', '.pyc', '.pyo',
)
SHA256_PATTERN = re.compile(r'[0-9a-f]{64}\Z')


def tracked_files(root: Path) -> list[str]:
    result = subprocess.run(
        ['git', '-C', str(root), 'ls-files', '-z', '--cached'],
        capture_output=True, check=False,
    )
    if result.returncode:
        raise ValueError('Cannot list tracked files; run this check inside a Git checkout.')
    return sorted(set(result.stdout.decode('utf-8').rstrip('\0').split('\0')) - {''})


def inside_root(root: Path, relative: object) -> Path:
    if not isinstance(relative, str) or not relative:
        raise ValueError('Repository path must be a nonempty relative path.')
    name = PurePosixPath(relative)
    if (name.is_absolute() or '..' in name.parts or '\\' in relative
            or not name.parts or name.as_posix() != relative):
        raise ValueError(f'Invalid or escaping repository path: {relative!r}')
    target = root.joinpath(*name.parts)
    try:
        resolved = target.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f'Cannot resolve repository path: {relative!r}') from exc
    if not resolved.is_relative_to(root):
        raise ValueError(f'Repository path resolves outside the repository: {relative!r}')
    return target


def sha256_file(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_evidence(root: Path, manifest: Path, errors: list[str]) -> int:
    """Check an optional private manifest against this checkout and its HEAD."""
    try:
        if manifest.resolve().is_relative_to(root):
            raise ValueError('Review evidence must be stored outside the source checkout.')
        inventory = json.loads(manifest.read_text(encoding='utf-8'))
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(f'{manifest}: cannot read external evidence ({exc}).')
        return 0
    if (not isinstance(inventory, dict) or type(inventory.get('schema_version')) is not int
            or inventory['schema_version'] != 1
            or not isinstance(inventory.get('files'), list) or not inventory['files']):
        errors.append(f'{manifest}: expected schema_version 1 and a nonempty files list.')
        return 0
    result = subprocess.run(
        ['git', '-C', str(root), 'rev-parse', '--verify', 'HEAD'],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        errors.append(f'{manifest}: cannot determine the source checkout HEAD commit.')
        return 0
    if inventory.get('source_commit') != result.stdout.strip():
        errors.append(f'{manifest}: source_commit must match the full source checkout HEAD commit.')
        return 0
    checked = 0
    seen = set()
    for index, entry in enumerate(inventory['files']):
        label = f'{manifest}: files[{index}]'
        if not isinstance(entry, dict):
            errors.append(f'{label}: expected an object.')
            continue
        relative, expected = entry.get('path'), entry.get('sha256')
        try:
            path = inside_root(root, relative)
            if relative in seen:
                raise ValueError(f'Duplicate evidence path: {relative!r}')
            seen.add(relative)
            if not isinstance(expected, str) or not SHA256_PATTERN.fullmatch(expected):
                raise ValueError(f'Invalid SHA-256 for {relative!r}')
            if not path.is_file():
                raise ValueError(f'Missing evidence file: {relative!r}')
            if sha256_file(path) != expected:
                raise ValueError(f'SHA-256 mismatch: {relative!r}; review the file and its provenance.')
        except (OSError, ValueError) as exc:
            errors.append(f'{label}: {exc}')
        else:
            checked += 1
    return checked


def excluded_tracked_reason(relative: str) -> str | None:
    path = PurePosixPath(relative)
    if path.parts[0] in PRIVATE_ROOT_DIRECTORIES:
        return 'local runtime, environment, or downloaded-asset directory'
    if '__pycache__' in path.parts:
        return 'generated Python cache'
    if path.name != '.env.example' and (path.name == '.env' or path.name.startswith('.env.')):
        return 'local environment configuration; use .env.example for the template'
    if path.name in PRIVATE_FILENAMES:
        return 'private deployment configuration or credentials'
    if (path.name.lower().endswith(EXCLUDED_ARTIFACT_SUFFIXES)
            or (path.suffix == '.bin' and path.name.startswith(('voices', 'kokoro', 'pytorch_model')))):
        return 'model, recording, private-key, or generated binary artifact'
    return None


def needs_inline_header(relative: str) -> bool:
    path = PurePosixPath(relative)
    if relative in IMPORTED_OR_GENERATED:
        return False
    return (
        path.name.endswith(SOURCE_SUFFIXES)
        or path.name in {'Dockerfile', 'SKILL.md'}
        or path.name in {'.env.example', '.gitignore', '.dockerignore'}
        or path.name.endswith('.dockerignore')
        or (path.suffix == '.txt' and path.name.startswith(('requirements', 'constraints')))
    )


def check_headers(root: Path, files: list[str], errors: list[str]) -> int:
    checked = 0
    for relative in files:
        if not needs_inline_header(relative):
            continue
        try:
            path = inside_root(root, relative)
            with path.open(encoding='utf-8') as stream:
                # Stacked upstream notices can exceed 32 lines. For these Python
                # adapters, inspect only leading comments, never executable code.
                if relative in MIXED_LICENSE_FILES:
                    lines = []
                    for line in stream:
                        if line.strip() and not line.lstrip().startswith('#'):
                            break
                        lines.append(line)
                    header = ''.join(lines)
                else:
                    header = ''.join(next(stream, '') for _ in range(32))
        except (OSError, ValueError) as exc:
            errors.append(f'{relative}: cannot inspect header ({type(exc).__name__}).')
            continue
        copyrights = re.findall(r'SPDX-FileCopyrightText:[ \t]*([^\r\n]+)', header)
        expressions = re.findall(r'SPDX-License-Identifier:[ \t]*([^\r\n]+)', header)
        expressions = [value.removesuffix('*/').removesuffix('-->').strip() for value in expressions]
        expected = MIXED_LICENSE_FILES.get(relative, 'Apache-2.0')
        if not copyrights:
            errors.append(f'{relative}: missing SPDX-FileCopyrightText in its leading header.')
        if expressions != [expected]:
            errors.append(f'{relative}: expected one SPDX-License-Identifier: {expected} in its header.')
        if copyrights and expressions == [expected]:
            checked += 1
    return checked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1],
                        help='Git checkout to check; defaults to this script\'s repository.')
    parser.add_argument('--evidence', type=Path,
                        help='Optional private JSON checksum manifest stored outside the checkout; '
                             'must identify this checkout HEAD in source_commit.')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    errors: list[str] = []
    for name in REQUIRED_DOCUMENTS:
        try:
            path = inside_root(root, name)
            if not path.is_file() or not path.stat().st_size:
                errors.append(f'{name}: required release document is missing or empty.')
        except (OSError, ValueError) as exc:
            errors.append(f'{name}: cannot inspect required release document ({exc}).')
    evidence_files = check_evidence(root, args.evidence, errors) if args.evidence else None
    try:
        files = tracked_files(root)
    except (OSError, ValueError) as exc:
        errors.append(str(exc))
        files = []
    if not files:
        errors.append('No Git-tracked files to inspect.')
    for relative in files:
        reason = excluded_tracked_reason(relative)
        if reason:
            errors.append(f'{relative!r}: tracked {reason}; keep it outside the release source tree.')
    headers = check_headers(root, files, errors)
    if errors:
        print('Release metadata checks failed:', file=sys.stderr)
        for error in errors:
            print(f'- {error}', file=sys.stderr)
        return 1
    print(f'Release metadata checks passed: {len(REQUIRED_DOCUMENTS)} required documents, '
          f'{headers} SPDX headers, {len(files)} tracked paths.')
    if evidence_files is None:
        print('External evidence checks skipped; supply --evidence PATH to verify private hashes.')
    else:
        print(f'External evidence checks passed: {evidence_files} file hashes matched for HEAD.')
    print('Scope: current source-tree metadata only; not release approval, a secret scan, '
          'or a complete dependency/artifact SBOM.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
