# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Allocation recovery without a model, CUDA, speaker, or robot."""
import unittest
from unittest.mock import patch

import numpy as np

from speech.scripts import worker
from speech.text import spoken_text


class KokoroStub:
    def __init__(self, fail=None):
        self.fail = fail or (lambda text: None)
        self.calls = []
        self.successful = []

    def create(self, text, **settings):
        self.calls.append((text, settings))
        error = self.fail(text)
        if error is not None:
            raise error
        self.successful.append(text)
        # Distinct nonzero PCM makes repetition/order visible after joining.
        return np.full(24, len(self.successful), dtype=np.float32), 24000


class SpeechSynthesisTests(unittest.TestCase):
    def setUp(self):
        self.events = self.enterContext(patch.object(worker, 'event'))

    def synthesize(self, kokoro, text, cancelled=lambda: False):
        return worker.synthesize(kokoro, text, 'bm_george', .92, 'en-gb', cancelled)

    def assert_complete(self, kokoro, samples, text):
        self.assertEqual(' '.join(kokoro.successful), ' '.join(spoken_text(text).split()))
        np.testing.assert_array_equal(samples[samples != 0],
                                      np.repeat(np.arange(1, len(kokoro.successful) + 1), 24))
        self.assertTrue(all(options == {'voice': 'bm_george', 'speed': .92, 'lang': 'en-gb'}
                            for _, options in kokoro.calls))

    def test_long_reply_uses_smaller_chunks_without_losing_words(self):
        text = ('You and your friends carefully explore the ancient castle while the silver bell rings nearby ' * 8).strip() + '.'
        kokoro = KokoroStub()
        samples, rate = self.synthesize(kokoro, text)
        self.assertEqual(rate, 24000)
        self.assertTrue(all(len(phrase) <= 80 for phrase, _ in kokoro.calls))
        self.assert_complete(kokoro, samples, text)
        self.events.assert_not_called()

    def test_allocation_failure_splits_only_failed_phrase_and_preserves_audio(self):
        text = 'Ready. Your friends carefully approach the castle and quietly open the wooden gate.'
        kokoro = KokoroStub(lambda phrase: RuntimeError('Failed to allocate memory for requested buffer')
                            if len(phrase) > 40 else None)
        samples, _ = self.synthesize(kokoro, text)
        self.assert_complete(kokoro, samples, text)
        self.assertEqual([phrase for phrase, _ in kokoro.calls].count('Ready.'), 1)
        self.assertGreater(self.events.call_count, 0)
        self.assertTrue(all(call.args == ('synthesis_retry',) for call in self.events.call_args_list))

    def test_recognized_allocator_errors_recover_on_existing_session(self):
        phrase = 'The brave party quietly crosses the bridge toward the treasure.'
        for error in (MemoryError(), RuntimeError('std::bad_alloc'),
                      RuntimeError('CUDA failure 2: out of memory'),
                      RuntimeError('cudaErrorMemoryAllocation')):
            with self.subTest(error=repr(error)):
                kokoro = KokoroStub(lambda text: error if text == phrase else None)
                samples, _ = self.synthesize(kokoro, phrase)
                self.assert_complete(kokoro, samples, phrase)
                self.assertEqual(len(kokoro.calls), 3)

    def test_real_bfc_arena_cap_failure_retries_smaller_text(self):
        error = RuntimeError(
            '[ONNXRuntimeError] : 1 : FAIL : Non-zero status code returned while running Conv node. '
            '/bfc_arena.cc:359 BFCArena::AllocateRawInternal(size_t,bool,onnxruntime::Stream*) '
            'Available memory of 43041024 is smaller than requested bytes of 48276736')
        text = 'The brave party quietly crosses the bridge toward the treasure.'
        kokoro = KokoroStub(lambda phrase: error if phrase == text else None)
        samples, _ = self.synthesize(kokoro, text)
        self.assert_complete(kokoro, samples, text)
        self.assertEqual(len(kokoro.calls), 3)
        self.events.assert_called_once()

    def test_unrelated_arena_failure_is_not_retried(self):
        error = RuntimeError(
            '[ONNXRuntimeError] FAIL : BFCArena::AllocateRawInternal invalid arena configuration')
        kokoro = KokoroStub(lambda _: error)
        with self.assertRaisesRegex(RuntimeError, 'invalid arena configuration'):
            self.synthesize(kokoro, 'The brave party quietly crosses the bridge.')
        self.assertEqual(len(kokoro.calls), 1)
        self.events.assert_not_called()

    def test_unrelated_onnx_failure_is_not_retried(self):
        error = RuntimeError('[ONNXRuntimeError] FAIL : invalid input tensor shape')
        kokoro = KokoroStub(lambda _: error)
        with self.assertRaisesRegex(RuntimeError, 'invalid input tensor shape'):
            self.synthesize(kokoro, 'The brave party quietly crosses the bridge.')
        self.assertEqual(len(kokoro.calls), 1)
        self.events.assert_not_called()

    def test_repeated_allocation_failure_stops_with_bounded_retries(self):
        kokoro = KokoroStub(lambda _: RuntimeError('std::bad_alloc'))
        with self.assertRaisesRegex(RuntimeError, 'std::bad_alloc'):
            self.synthesize(kokoro, 'Many brave friends carefully enter the ancient castle together at sunset.')
        self.assertLessEqual(len(kokoro.calls), 4)
        self.assertLessEqual(self.events.call_count, 3)
        self.assertEqual(kokoro.successful, [])

    def test_retry_budget_remains_bounded_even_after_some_parts_succeed(self):
        # Five long words require a fourth split to get every child below24.
        text = ' '.join(['abcdefghijklmno'] * 5)
        kokoro = KokoroStub(lambda phrase: MemoryError() if len(phrase) > 24 else None)
        with self.assertRaises(MemoryError):
            self.synthesize(kokoro, text)
        self.assertEqual(len(kokoro.calls), 7)
        self.assertEqual(len(kokoro.successful), 3)
        self.assertEqual(self.events.call_count, 3)

    def test_minimum_phrase_and_single_word_fail_once(self):
        for text in ('Roll now.', 'Supercalifragilisticexpialidocious'):
            with self.subTest(text=text):
                kokoro = KokoroStub(lambda _: RuntimeError('std::bad_alloc'))
                with self.assertRaisesRegex(RuntimeError, 'std::bad_alloc'):
                    self.synthesize(kokoro, text)
                self.assertEqual(len(kokoro.calls), 1)

    def test_retry_parts_do_not_add_extra_dm_message_pauses(self):
        messages = ['The party carefully crosses the ancient bridge toward the castle.', 'Your turn.']
        kokoro = KokoroStub(lambda phrase: MemoryError() if len(phrase) > 40 else None)
        samples, rate = self.synthesize(kokoro, '\n\n'.join(messages))
        self.assert_complete(kokoro, samples, ' '.join(messages))
        short_gaps = len(kokoro.successful) - 2
        self.assertEqual(np.count_nonzero(samples == 0), int(rate * 1.0) + short_gaps * int(rate * .09))

    def test_cancel_before_retry_does_not_start_another_inference(self):
        kokoro = KokoroStub(lambda _: MemoryError())
        samples, _ = self.synthesize(kokoro, 'The brave party quietly crosses the ancient bridge.',
                                     lambda: bool(kokoro.calls))
        self.assertIsNone(samples)
        self.assertEqual(len(kokoro.calls), 1)
        self.events.assert_not_called()

    def test_cancel_during_recovery_discards_successful_prefix(self):
        kokoro = KokoroStub(lambda phrase: MemoryError() if len(phrase) > 40 else None)
        samples, _ = self.synthesize(kokoro, 'The brave party quietly crosses the ancient bridge.',
                                     lambda: bool(kokoro.successful))
        self.assertIsNone(samples)
        self.assertEqual(len(kokoro.successful), 1)
        self.assertEqual(len(kokoro.calls), 2)

    def test_cancel_during_final_chunk_discards_reply(self):
        kokoro = KokoroStub()
        samples, _ = self.synthesize(kokoro, 'Welcome.', lambda: bool(kokoro.successful))
        self.assertIsNone(samples)
        self.assertEqual(len(kokoro.calls), 1)


if __name__ == '__main__':
    unittest.main()
