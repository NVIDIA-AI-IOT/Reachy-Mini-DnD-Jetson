# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bounded Kokoro allocation recovery on the existing inference session."""
from collections import deque


MAX_PHRASE_CHARACTERS = 80
MIN_SPLIT_CHARACTERS = 24
MAX_ALLOCATION_SPLITS = 3


def _allocation_failure(error):
    if isinstance(error, MemoryError):
        return True
    message = str(error).casefold()
    arena_limit = all(marker in message for marker in (
        'bfcarena::allocaterawinternal',
        'available memory',
        'smaller than requested bytes',
    ))
    return arena_limit or any(marker in message for marker in (
        'std::bad_alloc',
        'failed to allocate memory',
        'cudaerrormemoryallocation',
        'cuda_error_out_of_memory',
    )) or ('cuda' in message and 'out of memory' in message)


def _smaller_phrases(phrase):
    # At least one whole word per child; never retry a word by changing it.
    words = phrase.split()
    if len(phrase) <= MIN_SPLIT_CHARACTERS or len(words) < 2:
        return None
    split = min(range(1, len(words)),
                key=lambda index: abs(len(' '.join(words[:index])) - len(phrase) / 2))
    return (' '.join(words[:split]), ' '.join(words[split:]))


def create_parts(kokoro, phrase, voice, speed, lang, cancelled, on_retry):
    """Yield each successful part once, in order; never replace the CUDA session.

    A failing phrase can split at most three times (at most seven calls total).
    Already successful parts are retained by the caller, so recovery cannot
    repeat their speech. The complete reply is played only after synthesis.
    """
    pending = deque([phrase])
    splits = 0
    while pending:
        if cancelled():
            return
        current = pending.popleft()
        smaller = None
        try:
            if callable(getattr(kokoro, 'create_cancellable', None)):
                samples, rate = kokoro.create_cancellable(
                    current, voice=voice, speed=speed, lang=lang, cancelled=cancelled)
            else:
                samples, rate = kokoro.create(current, voice=voice, speed=speed, lang=lang)
        except Exception as error:
            if cancelled():
                return
            if not _allocation_failure(error) or splits >= MAX_ALLOCATION_SPLITS:
                raise
            smaller = _smaller_phrases(current)
            if smaller is None:
                raise
        # Leave the exception scope before retrying, releasing its traceback
        # and any temporary buffers referenced by the failed inference call.
        if smaller is not None:
            splits += 1
            on_retry(characters=len(current), parts=len(smaller), split=splits)
            pending.extendleft(reversed(smaller))
        else:
            if cancelled():
                return
            yield samples, rate
