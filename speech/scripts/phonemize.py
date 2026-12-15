#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""CPU-only pronunciation service. Launched with -I from a separate clean venv."""
import ctypes
import json
import os
from pathlib import Path
import signal
import sys

# Import only the standalone boundary module, not the application package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from process_boundary import assert_clean, install_boundary
sys.path.pop(0)


def emit(data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def main():
    try:
        if sys.prefix == sys.base_prefix:
            raise RuntimeError('A dedicated phonemizer virtual environment is required')
        config = Path(sys.prefix, 'pyvenv.cfg').read_text().lower().replace(' ', '')
        if 'include-system-site-packages=true' in config:
            raise RuntimeError('The phonemizer venv must not include system site packages')
        install_boundary('phonemizer')
        # Stop if the worker is force-killed; ordinary pipe EOF also exits below.
        parent = os.getppid()
        if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise RuntimeError('Could not install parent-death cleanup')
        if os.getppid() != parent:
            return
        import espeakng_loader
        import phonemizer
        from phonemizer.backend.espeak.wrapper import EspeakWrapper
        EspeakWrapper.set_library(espeakng_loader.get_library_path())
        EspeakWrapper.set_data_path(espeakng_loader.get_data_path())
        # Load the selected shared library now, so the ready audit includes it.
        ctypes.CDLL(espeakng_loader.get_library_path())
        emit({'event': 'ready', 'audit': assert_clean('phonemizer')})
        if sys.argv[1:] == ['--check']:
            return 0
    except Exception as exc:
        emit({'event': 'error', 'error': str(exc)[:240]})
        return 1
    while True:
        line = sys.stdin.buffer.readline(16385)
        if not line:
            return 0
        if len(line) > 16384 or not line.endswith(b'\n'):
            return 1
        identifier = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or type(request.get('id')) is not int:
                raise ValueError('Invalid request ID')
            identifier = request['id']
            if request.get('op') == 'audit':
                result = {'audit': assert_clean('phonemizer')}
            elif request.get('op') == 'phonemize':
                text, lang = request.get('text'), request.get('lang')
                if not isinstance(text, str) or not text.strip() or len(text) > 512:
                    raise ValueError('Invalid text length')
                if not isinstance(lang, str) or not lang or len(lang) > 32:
                    raise ValueError('Invalid language')
                assert_clean('phonemizer')
                output = phonemizer.phonemize(text.strip(), lang, preserve_punctuation=True, with_stress=True)
                assert_clean('phonemizer')
                if not isinstance(output, str) or len(output) > 4096:
                    raise ValueError('Pronunciation output exceeds limit')
                result = {'phonemes': output}
            else:
                raise ValueError('Unknown operation')
            emit({'id': identifier, **result})
        except Exception as exc:
            emit({'id': identifier, 'error': str(exc)[:240]})


if __name__ == '__main__':
    raise SystemExit(main())
