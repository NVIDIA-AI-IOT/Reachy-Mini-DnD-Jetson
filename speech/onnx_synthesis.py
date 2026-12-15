# SPDX-FileCopyrightText: Copyright (c) 2025 github.com/thewh1teagle
# SPDX-FileCopyrightText: Copyright (c) 2013--2023, librosa development team.
#
# Upstream Kokoro-derived portions retain this MIT notice:
# Copyright (c) 2025 github.com/thewh1teagle
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
#
# The librosa-derived trimming retains this ISC notice:
# Copyright (c) 2013--2023, librosa development team.
#
# Permission to use, copy, modify, and/or distribute this software for any purpose
# with or without fee is hereby granted, provided that the above copyright notice
# and this permission notice appear in all copies.
#
# THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH
# REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND
# FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT,
# OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE,
# DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS
# ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS
# SOFTWARE.
#
# NVIDIA modifications:
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 AND MIT AND ISC

"""Kokoro ONNX inference without importing its GPL phonemization dependencies.

The model input, vocabulary filtering and punctuation batching contract is adapted
from MIT-licensed kokoro-onnx 0.5.0 (__init__.py, tokenizer.py and config.json).
The mono-only RMS silence trimming below is adapted from its ISC-licensed trim.py
(originally librosa). See THIRD-PARTY-NOTICES.md and LICENSES/{MIT,ISC}.txt.

Reference source: https://pypi.org/project/kokoro-onnx/0.5.0/
Source archive SHA-256: 5beb15f085e2828ed8d493f792c079af857103ab2dceaa1e112b1760587ac96a

Do not replace this adapter with an import of kokoro_onnx, including one of its
submodules: the package initializer imports phonemizer before any inference API
can be used. The injected phonemizer must be the separate CPU process client.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

import numpy as np

from speech.phonemizer import SpeechCancelled


SAMPLE_RATE = 24000
MAX_PHONEME_LENGTH = 510


def load_vocab():
    """Read the pinned model vocabulary as data; execute no upstream package."""
    return json.loads(Path(__file__).with_name('kokoro_vocab.json').read_text(encoding='utf-8'))['vocab']


def trim_audio(samples):
    """Preserve Kokoro 0.5.0's mono float PCM trimming (ISC/librosa-derived).

    Frames are centered, zero padded and spaced 512 samples apart. Silence is
    measured 60 dB below peak RMS, using 2048-sample frames. As in the upstream
    implementation, all-zero audio remains untrimmed with this relative floor.
    """
    samples = np.asarray(samples)
    if samples.ndim != 1:
        raise ValueError('Kokoro must return one-dimensional mono PCM')
    if not samples.size:
        return samples, np.array([0, 0])
    padded = np.pad(samples, (1024, 1024), mode='constant')
    frames = np.lib.stride_tricks.sliding_window_view(padded, 2048)[::512]
    rms = np.sqrt(np.mean(np.square(frames, dtype=np.float32), axis=1))
    reference = np.max(rms)
    power = np.square(rms)
    db = 10.0 * np.log10(np.maximum(1e-10, power))
    db -= 10.0 * np.log10(np.maximum(1e-10, reference ** 2))
    audible = np.flatnonzero(db > -60)
    if not audible.size:
        start, end = 0, 0
    else:
        start = int(audible[0]) * 512
        end = min(len(samples), (int(audible[-1]) + 1) * 512)
    return samples[start:end], np.array([start, end])


def _split_phonemes(phonemes):
    """Preserve the pinned runtime's punctuation batching for bounded phrases."""
    batches = []
    current = ''
    for part in re.split(r'([.,!?;])', phonemes):
        part = part.strip()
        if not part:
            continue
        if len(current) + len(part) + 1 >= MAX_PHONEME_LENGTH:
            if current:
                batches.append(current.strip())
            current = part
        elif part in '.,!?;':
            current += part
        else:
            current += (' ' if current else '') + part
    if current:
        batches.append(current.strip())
    return batches


class OnnxKokoro:
    """An existing ONNX session plus a separately executed phonemizer client.

    Only the pinned Kokoro v1.0 ``tokens/style/speed`` graph is accepted. Its
    legacy style-row selection is intentionally retained to avoid changing the
    voice while addressing the process boundary. This class owns its voice
    archive and phonemizer client; close it on worker shutdown.
    """

    def __init__(self, session, voices_path, phonemizer):
        inputs = {item.name: item.type for item in session.get_inputs()}
        if inputs != {'tokens': 'tensor(int64)', 'style': 'tensor(float)', 'speed': 'tensor(float)'}:
            raise ValueError('Expected the pinned Kokoro v1.0 tokens/style/speed ONNX graph')
        self.sess = session
        self.phonemizer = phonemizer
        self.vocab = load_vocab()
        self.voices = np.load(voices_path, allow_pickle=False)

    def close(self):
        try:
            self.phonemizer.close()
        finally:
            self.voices.close()

    def create_cancellable(self, text, voice, speed=1.0, lang='en-us', *, cancelled=lambda: False):
        return self.create(text, voice, speed, lang, cancelled=cancelled)

    def create(self, text, voice, speed=1.0, lang='en-us', is_phonemes=False,
               trim=True, *, cancelled=lambda: False):
        if cancelled():
            raise SpeechCancelled('Speech was cancelled before phonemization')
        if not isinstance(text, str):
            raise TypeError('Speech text must be a string')
        if isinstance(speed, bool) or not math.isfinite(speed) or not 0.5 <= speed <= 2.0:
            raise ValueError('Speech speed must be between 0.5 and 2.0')
        if not isinstance(voice, str) or voice not in self.voices:
            raise ValueError('Voice is not in the installed Kokoro voices')
        style = self.voices[voice]
        if style.ndim != 3 or style.shape[1:] != (1, 256):
            raise ValueError('Expected Kokoro voice vectors with shape [length, 1, 256]')
        phonemes = text if is_phonemes else self.phonemizer.phonemize(text.strip(), lang, cancelled=cancelled)
        if cancelled():
            raise SpeechCancelled('Speech was cancelled during phonemization')
        if not isinstance(phonemes, str):
            raise TypeError('Phonemizer must return a string')
        phonemes = ''.join(char for char in phonemes if char in self.vocab).strip()
        audio = []
        for batch in _split_phonemes(phonemes):
            if cancelled():
                raise SpeechCancelled('Speech was cancelled before inference')
            token_ids = [self.vocab[char] for char in batch]
            # The released voice archive has 510 rows; row 510 does not exist.
            # The worker supplies short phrases. Fail cleanly for an oversized
            # phonemization instead of silently dropping words or indexing past it.
            if len(token_ids) >= min(MAX_PHONEME_LENGTH, len(style)):
                raise ValueError('Phoneme phrase is too long for the pinned Kokoro voice; use shorter phrases')
            inputs = {
                'tokens': np.asarray([[0, *token_ids, 0]], dtype=np.int64),
                'style': np.asarray(style[len(token_ids)], dtype=np.float32),
                'speed': np.asarray([speed], dtype=np.float32),
            }
            samples = np.asarray(self.sess.run(None, inputs)[0], dtype=np.float32)
            if cancelled():
                raise SpeechCancelled('Speech was cancelled during inference')
            if samples.ndim != 1 or not np.all(np.isfinite(samples)):
                raise ValueError('Kokoro returned invalid mono PCM')
            if trim:
                samples, _ = trim_audio(samples)
            audio.append(samples)
        if cancelled():
            raise SpeechCancelled('Speech was cancelled after inference')
        return (np.concatenate(audio) if audio else np.empty(0, dtype=np.float32)), SAMPLE_RATE
