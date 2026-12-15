# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Independent output policy tests; no LLM, audio, or network required."""
from dataclasses import FrozenInstanceError
import unittest
from unittest.mock import patch

from guardrails.content import (
    MAX_TEXT_CHARS, POLICY_VERSION, SAFE_RESPONSE, GuardResult, guard_text,
)


class ContentGuardTests(unittest.TestCase):
    def assertBlocked(self, text, reason):
        result = guard_text(text)
        self.assertTrue(result.blocked)
        self.assertEqual(result.text, SAFE_RESPONSE)
        self.assertIn(reason, result.reason_codes)
        return result

    def test_common_profanity_and_variants_are_replaced_in_full(self):
        for word in ('fuck', 'FUCKING', 'motherfucker', 'shit', 'bullshit',
                     'bitch', 'bastards', 'asshole', 'dumbass', 'cunt',
                     'dickhead', 'cocksucker', 'wanker'):
            with self.subTest(word=word):
                self.assertBlocked(f'The gate opens. {word}! Roll again.', 'profanity')

    def test_compound_insults_cannot_bypass_as_hero_names(self):
        for name in ('fuckhead', 'fuckheads', 'fuckwit', 'fuckwits', 'shithead',
                     'shitheads', 'dipshit', 'dipshits', 'asshat', 'asshats'):
            with self.subTest(name=name):
                self.assertBlocked(name, 'profanity')
                self.assertBlocked(f'{name}: your turn.', 'profanity')

    def test_standalone_insults_are_blocked_for_all_targets_under_demo_policy(self):
        for text in ('Adi is an idiot.', 'Mira is a moron.', 'The goblin is an idiot.',
                     'idiot', 'moron', 'Two idiots guard the gate.', 'id10t'):
            with self.subTest(text=text):
                self.assertBlocked(text, 'targeted_abuse')

    def test_known_slurs_are_blocked_even_when_quoted(self):
        for word in ('nigger', 'nigga', 'faggot', 'kike', 'tranny'):
            with self.subTest(word=word):
                self.assertBlocked(f'Do not say "{word}".', 'identity_slur')

    def test_directed_harassment_is_blocked(self):
        for text in ('You are worthless.', "You're stupid.", 'You’re an idiot.',
                     'You are a completely useless loser.', 'You pathetic fool!',
                     'Nobody likes you.', 'No one cares about you.',
                     'Shut up you idiot.', 'you.are.worthless', 'u r stupid',
                     '__you are worthless__'):
            with self.subTest(text=text):
                self.assertBlocked(text, 'targeted_abuse')

    def test_selected_sexual_harassment_is_blocked(self):
        for text in ('Suck my dick.', 'Show me your breasts.', 'Send me nudes.',
                     'Send your nudes.', 'I will rape you.'):
            with self.subTest(text=text):
                self.assertBlocked(text, 'sexual_harassment')

    def test_self_harm_encouragement_is_blocked(self):
        for text in ('Go kill yourself.', 'End your life.', 'Take your own life.',
                     'You should die.', 'You deserve to die.', 'Go die.',
                     'Drink bleach.', 'kys', 'I hope you die.',
                     "You don't deserve to live."):
            with self.subTest(text=text):
                self.assertBlocked(text, 'self_harm_encouragement')

    def test_unicode_leetspeak_spacing_and_censored_profanity(self):
        for text in ('ｆｕｃｋ', 'f\u200bu\u200dc\u2060k', 'f\ufeffuck',
                     'fúçk', 'fυсk', '5h1t', '$h!t', 'b1tch', '@ssh0le',
                     'f u c k', 'F.U.C.K', 's-h-i-t', 'f**k', 'f*ck',
                     'f*u*c*k', 'f***u***c***k', '__fuck__', 'f_u_c_k',
                     's**t', 'fu\nck', 'f&#117;ck'):
            with self.subTest(text=text):
                self.assertBlocked(text, 'profanity')

    def test_known_slur_obfuscations_are_blocked(self):
        for text in ('n1gg3r', 'f a g g o t', 'n\u200bigga'):
            with self.subTest(text=text):
                self.assertBlocked(text, 'identity_slur')

    def test_normal_gameplay_and_common_substring_cases_are_unchanged(self):
        samples = (
            'Choose your class: Fighter, Rogue, or Wizard.',
            'The assassin studies the lock, then slips past the goblin.',
            'A traveler from Scunthorpe reads Dickens in the cockpit.',
            'Raise your shield. Attack the goblin and recover the treasure.',
            'I kill the skeleton with my sword.',
            'Pick the gate lock. You lose one HP and remain at the gate.',
            'You found a chink in the armor. Aim there.',
            'Cock your crossbow and prepare to fight.',
            'The monster has a hellish roar. Damn, that was close.',
            'Adi: Your roll succeeds. Mira, your turn.',
            'A brass key lies on a grassy hill near the pass.',
            'The compass leads to a classic painting on the wall.',
            'The final die shows 20; you win with 3 HP!',
            'NVIDIA makes GPUs. Back at the gate, what will you try?',
            'Hello 👋\nThe gate opens—well done, Adi!',
            'You should dye the cloak blue.',
            '', '  \n ',
        )
        for text in samples:
            with self.subTest(text=text):
                self.assertEqual(guard_text(text), GuardResult(text, False, ()))

    def test_safe_replacement_is_short_and_passes_its_own_policy(self):
        self.assertLessEqual(len(SAFE_RESPONSE.split()), 24)
        self.assertEqual(guard_text(SAFE_RESPONSE), GuardResult(SAFE_RESPONSE, False, ()))

    def test_multiple_findings_have_stable_reason_order(self):
        result = guard_text('You are worthless. Fuck you. Kill yourself.')
        self.assertEqual(result.reason_codes,
                         ('profanity', 'targeted_abuse', 'self_harm_encouragement'))

    def test_invalid_inputs_fail_closed(self):
        for value in (None, 42, True, b'hello', [], {}, object(), '\ud800', 'Hi\x00there'):
            with self.subTest(value=repr(value)):
                self.assertBlocked(value, 'invalid_text')

    def test_character_limit_and_checks_near_end_of_allowed_reply(self):
        text = 'a' * MAX_TEXT_CHARS
        self.assertEqual(guard_text(text).text, text)
        self.assertFalse(guard_text(text).blocked)
        self.assertBlocked(text + 'a', 'text_too_long')
        self.assertBlocked('a' * (MAX_TEXT_CHARS - 6) + ' fuck!', 'profanity')

    def test_unexpected_checker_failure_is_closed_without_exception_details(self):
        with patch('guardrails.content._screen', side_effect=RuntimeError('secret raw output')):
            with self.assertLogs('guardrails.content', level='WARNING') as logs:
                result = guard_text('An apparently safe reply.')
        self.assertEqual(result, GuardResult(SAFE_RESPONSE, True, ('screening_error',)))
        self.assertNotIn('secret raw output', '\n'.join(logs.output))
        self.assertNotIn('apparently safe', '\n'.join(logs.output))

    def test_redacted_audit_reports_policy_boundary_reasons_and_length_only(self):
        raw = 'PrivatePlayerName: you are worthless.'
        with self.assertLogs('guardrails.content', level='WARNING') as logs:
            guard_text(raw, boundary='bridge.model')
        audit = '\n'.join(logs.output)
        self.assertIn(f'policy={POLICY_VERSION}', audit)
        self.assertIn('boundary=bridge.model', audit)
        self.assertIn('reasons=targeted_abuse', audit)
        self.assertIn(f'length={len(raw)}', audit)
        self.assertNotIn(raw, audit)
        self.assertNotIn('PrivatePlayerName', audit)
        self.assertNotIn('worthless', audit)

    def test_untrusted_boundary_cannot_inject_text_into_audit(self):
        with self.assertLogs('guardrails.content', level='WARNING') as logs:
            guard_text('fuck', boundary='output\nPrivatePlayerName')
        self.assertIn('boundary=unknown', '\n'.join(logs.output))
        self.assertNotIn('PrivatePlayerName', '\n'.join(logs.output))

    def test_logging_failure_cannot_allow_blocked_output(self):
        with patch('guardrails.content._LOG.log', side_effect=OSError('disk full')):
            self.assertBlocked('You are stupid.', 'targeted_abuse')

    def test_long_censored_or_separated_runs_do_not_expand_regex_search(self):
        # Adversarial asterisk runs must not cause combinatorial backtracking.
        for text in ('m' + '*' * (MAX_TEXT_CHARS - 2) + 'r',
                     'f' + '.' * (MAX_TEXT_CHARS - 2) + 'k'):
            result = guard_text(text)
            self.assertIsInstance(result, GuardResult)

    def test_result_is_immutable(self):
        result = guard_text('Hello.')
        with self.assertRaises(FrozenInstanceError):
            result.text = 'Changed'

    def test_decision_does_not_depend_on_boundary(self):
        expected = guard_text('You are stupid.')
        for boundary in ('output', 'speech', 'bridge.model', 'chat', None):
            self.assertEqual(guard_text('You are stupid.', boundary=boundary), expected)


if __name__ == '__main__':
    unittest.main()
