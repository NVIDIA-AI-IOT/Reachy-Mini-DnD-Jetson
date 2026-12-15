# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pronunciation and chunking checks without loading Kokoro or robot hardware."""
import unittest

import numpy as np

from speech.text import spoken_text
from speech.scripts.worker import synthesize


class KokoroStub:
    def __init__(self):
        self.calls = []

    def create(self, text, **options):
        self.calls.append((text, options))
        return np.ones(24, dtype=np.float32), 24000


class SpeechTextTests(unittest.TestCase):
    def test_standalone_d20_spellings_are_expanded(self):
        for token in ('D20', 'd20', 'D 20', 'D-20', 'd - 20'):
            with self.subTest(token=token):
                self.assertEqual(spoken_text(f'Adi: use a {token}.'),
                                 'Adi: use a twenty-sided die.')

    def test_roll_prompt_has_one_natural_article(self):
        for text in ('Roll D20.', 'Roll the D20.', 'Roll D 20.'):
            with self.subTest(text=text):
                self.assertEqual(spoken_text(text), 'Roll the twenty-sided die.')
        self.assertEqual(spoken_text('You can roll a D20.'),
                         'You can roll a twenty-sided die.')

    def test_words_identifiers_and_other_numbers_are_untouched(self):
        text = 'playerD20 D201 D20_token room-D20 D20-room D20.1 dicey Adi rolls 20.'
        self.assertEqual(spoken_text(text), text)

    def test_direct_dice_prompts_use_plain_roll_wording(self):
        self.assertEqual(spoken_text('Roll the dice when ready.'), 'Make your roll when ready.')
        self.assertEqual(spoken_text('Adi: roll the dice. Roll dice to continue.'),
                         'Adi: make your roll. Make your roll to continue.')

    def test_narrative_dice_mentions_keep_their_meaning(self):
        text = 'The goblins roll the dice and argue. A die lies beside the chest.'
        self.assertEqual(spoken_text(text), text)

    def test_browser_text_and_existing_spoken_text_are_preserved(self):
        chat = 'Adi: Roll D20 when ready.'
        speech = spoken_text(chat)
        self.assertEqual(chat, 'Adi: Roll D20 when ready.')
        self.assertEqual(spoken_text(speech), speech)

    def test_normalized_text_reaches_kokoro_with_existing_voice_settings(self):
        kokoro = KokoroStub()
        samples, rate = synthesize(kokoro, 'Adi: Roll the D20. Roll the dice when ready.',
                                   'bm_george', .92, 'en-gb')
        self.assertEqual(kokoro.calls, [
            ('Adi: Roll the twenty-sided die.', {'voice': 'bm_george', 'speed': .92, 'lang': 'en-gb'}),
            ('Make your roll when ready.', {'voice': 'bm_george', 'speed': .92, 'lang': 'en-gb'}),
        ])
        self.assertEqual(rate, 24000)
        self.assertEqual(len(samples), 24 + int(24000 * .09) + 24)

    def test_expanded_long_reply_stays_within_gpu_chunk_limit(self):
        text = 'Adi: ' + 'take a D20 and choose your next move carefully ' * 12 + '.'
        kokoro = KokoroStub()
        synthesize(kokoro, text, 'bm_george', .92, 'en-gb')
        chunks = [call[0] for call in kokoro.calls]
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 80 for chunk in chunks))
        self.assertEqual(' '.join(chunks), ' '.join(spoken_text(text).split()))

    def test_message_boundary_has_exactly_one_second_of_silence(self):
        first = "Player 3 cuts the gate's rusty chain and steps inside."
        second = "Player 1, it’s your turn. Armor guards the courtyard. How do you get past?"
        plain, rate = synthesize(KokoroStub(), first + ' ' + second, 'bm_george', .92, 'en-gb')
        separated, _ = synthesize(KokoroStub(), first + '\n\n' + second, 'bm_george', .92, 'en-gb')
        self.assertEqual(len(separated) - len(plain), int(rate * 1.0) - int(rate * .09))
        gap_end = 24 + int(rate * 1.0)
        np.testing.assert_array_equal(separated[24:gap_end], np.zeros(int(rate * 1.0)))
        self.assertEqual(separated[gap_end], 1)
        self.assertEqual(separated[0], 1)
        self.assertEqual(separated[-1], 1)

    def test_every_dm_message_gets_the_pause_including_answers_and_roll_prompts(self):
        messages = ['Welcome, adventurers.', 'Yes, the bridge is unstable.', 'Adi, make your roll.']
        kokoro = KokoroStub()
        samples, rate = synthesize(kokoro, '\n\n'.join(messages), 'bm_george', .92, 'en-gb')
        self.assertEqual([call[0] for call in kokoro.calls], messages)
        self.assertEqual(len(samples), 3 * 24 + 2 * int(rate * 1.0))
        for index in range(2):
            start = (index + 1) * 24 + index * int(rate * 1.0)
            np.testing.assert_array_equal(samples[start:start + int(rate * 1.0)],
                                          np.zeros(int(rate * 1.0)))

    def test_blank_lines_separate_messages_even_without_punctuation(self):
        for separator in ('\n\n', '\r\n \r\n', '\n \n\n'):
            with self.subTest(separator=separator):
                kokoro = KokoroStub()
                samples, rate = synthesize(kokoro, '\n\nThe gate opens' + separator +
                                           'Adi, how do you cross?\n\n', 'bm_george', .92, 'en-gb')
                self.assertEqual([call[0] for call in kokoro.calls],
                                 ['The gate opens', 'Adi, how do you cross?'])
                self.assertEqual(len(samples), 48 + int(rate * 1.0))

    def test_line_wrap_inside_one_message_does_not_add_a_message_pause(self):
        samples, rate = synthesize(KokoroStub(), 'The gate opens.\nHow do you cross?',
                                   'bm_george', .92, 'en-gb')
        self.assertEqual(len(samples), 48 + int(rate * .09))

    def test_cancelled_message_boundary_discards_the_whole_reply(self):
        kokoro = KokoroStub()
        samples, _ = synthesize(kokoro, 'The gate opens\n\nYour turn', 'bm_george', .92,
                                'en-gb', lambda: bool(kokoro.calls))
        self.assertIsNone(samples)
        self.assertEqual([call[0] for call in kokoro.calls], ['The gate opens'])

    def test_cancellation_prevents_synthesis(self):
        kokoro = KokoroStub()
        samples, rate = synthesize(kokoro, 'Roll D20.', 'bm_george', .92, 'en-gb', lambda: True)
        self.assertIsNone(samples)
        self.assertEqual(rate, 24000)
        self.assertEqual(kokoro.calls, [])

    def test_cancellation_between_chunks_discards_the_reply(self):
        kokoro = KokoroStub()
        samples, rate = synthesize(kokoro, 'Roll D20. Roll the dice.', 'bm_george', .92,
                                   'en-gb', lambda: bool(kokoro.calls))
        self.assertIsNone(samples)
        self.assertEqual(rate, 24000)
        self.assertEqual([call[0] for call in kokoro.calls], ['Roll the twenty-sided die.'])


if __name__ == '__main__':
    unittest.main()
