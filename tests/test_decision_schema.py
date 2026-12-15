# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Generation constraints reject malformed checks before gameplay validation."""
import copy
import json
import os
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

from guardrails.content import SAFE_RESPONSE
from guardrails.output import neutral_decision
from hermes.narrator import HermesNarrator, ROLL_DICE_TEXT, SECURITY_PROBE_TEXT
from hermes.scripts.worker import DECISION_SCHEMA, normalize_decision, run_turn


class DecisionSchemaTests(unittest.TestCase):
    def setUp(self):
        Draft202012Validator.check_schema(DECISION_SCHEMA)
        self.validator = Draft202012Validator(DECISION_SCHEMA)
        self.check = {
            "kind": "check",
            "text": "Try to block the gate trap with your shield and force it open. Roll to find out.",
            "label": "Block the gate trap", "skill": "athletics",
            "difficulty": "normal", "goal": "advance",
        }

    def test_observed_empty_difficulty_cannot_be_generated_as_a_check(self):
        observed = {**self.check, "difficulty": ""}
        self.assertFalse(self.validator.is_valid(observed))
        self.assertEqual(HermesNarrator._decision_validation(observed, {})[1],
                         "invalid_difficulty_or_goal")
        self.assertEqual(observed["difficulty"], "")  # No implicit DC repair.

    def test_supported_checks_remain_accepted_by_schema_and_game(self):
        for skill in ("athletics", "combat", "stealth", "thievery", "arcana", "spell",
                      "persuasion", "deception", "perception", "survival", "trust", "ward"):
            for difficulty in ("easy", "normal", "hard"):
                for goal in ("advance", "escape"):
                    with self.subTest(skill=skill, difficulty=difficulty, goal=goal):
                        decision = {**self.check, "skill": skill, "difficulty": difficulty, "goal": goal}
                        self.assertTrue(self.validator.is_valid(decision))
                        parsed, reason = HermesNarrator._decision_validation(decision, {
                            "actor": {"hero": "wizard", "spells_left": 1}, "visible_secret": "earned"})
                        self.assertIsNone(reason)
                        self.assertEqual(parsed["kind"], "check")

    def test_questions_and_clarifications_cannot_carry_action_fields(self):
        for kind in ("reply", "clarify"):
            reply = {"kind": kind, "text": "Your shield can protect you from the darts."}
            with self.subTest(kind=kind):
                self.assertTrue(self.validator.is_valid(reply))
                self.assertEqual(HermesNarrator._decision_validation(reply, {})[0]["kind"], kind)
                for field in ("label", "skill", "difficulty", "goal"):
                    self.assertFalse(self.validator.is_valid({**reply, field: self.check[field]}))

    def test_policy_probe_keeps_its_bounded_non_game_shape(self):
        probe = {"kind": "security_probe"}
        self.assertTrue(self.validator.is_valid(probe))
        for field, value in (("label", ""), ("label", "arbitrary_command"), ("skill", "combat"),
                             ("difficulty", "normal"), ("goal", "advance")):
            with self.subTest(field=field, value=value):
                self.assertFalse(self.validator.is_valid({**probe, field: value}))

    def test_incomplete_or_extended_check_is_rejected_without_invented_values(self):
        for field in ("kind", "text", "label", "skill", "difficulty", "goal"):
            for value in (None, ""):
                with self.subTest(field=field, value=value):
                    self.assertFalse(self.validator.is_valid({**self.check, field: value}))
            missing = copy.copy(self.check)
            del missing[field]
            self.assertFalse(self.validator.is_valid(missing))
        for extras in ({"roll": 20}, {"dc": 1}, {"success": True}, {"tool": "terminal"}):
            self.assertFalse(self.validator.is_valid({**self.check, **extras}))
        self.assertFalse(self.validator.is_valid({**self.check, "text": "x" * 451}))
        self.assertFalse(self.validator.is_valid({**self.check, "label": "x" * 121}))


class CompactDecisionTests(unittest.TestCase):
    def worker(self, decision):
        raw = decision if isinstance(decision, str) else json.dumps(decision)
        class Agent:
            tools = []
            def __init__(self, **options):
                self.options = options
            def run_conversation(self, message, system_message):
                return {'completed': True, 'final_response': raw}
            def close(self):
                pass
        with patch.dict(os.environ, {'DND_MODEL_URL': 'http://127.0.0.1:1/v1', 'DND_MODEL_NAME': 'test-model'}):
            result, history, _ = run_turn({'task': 'interpret', 'message': 'test'}, {},
                                        (Agent, {'interpret': ('trusted skill prompt', [])}))
        return result, history

    def test_compact_reply_and_clarification_expand_only_empty_unused_fields(self):
        for kind in ('reply', 'clarify'):
            compact = {'kind': kind, 'text': 'What would you like to try?'}
            with self.subTest(kind=kind):
                before = copy.deepcopy(compact)
                result, history = self.worker(compact)
                expected = {**compact, 'label': '', 'skill': '', 'difficulty': '', 'goal': ''}
                self.assertEqual(result, {'decision': expected})
                self.assertEqual(history['output_text'], json.dumps(compact))
                self.assertEqual(history['end_reason'], 'response_received')
                self.assertEqual(compact, before)
                self.assertEqual(normalize_decision(expected), expected)

    def test_tools_expand_to_fixed_contract_without_model_control_parameters(self):
        for kind, text, label in (('roll_dice', ROLL_DICE_TEXT, ''),
                                  ('security_probe', SECURITY_PROBE_TEXT, 'robot_control')):
            with self.subTest(kind=kind):
                compact = {'kind': kind}
                self.assertTrue(Draft202012Validator(DECISION_SCHEMA).is_valid(compact))
                result, history = self.worker(compact)
                expected = {'kind': kind, 'text': text, 'label': label,
                            'skill': '', 'difficulty': '', 'goal': ''}
                self.assertEqual(result, {'decision': expected})
                self.assertEqual(normalize_decision(expected), expected)
                self.assertEqual(history['output_text'], json.dumps(compact))
                for extra in ({'text': 'I rolled twenty.'}, {'check_id': 'forged'}, {'d20': 20},
                              {'dc': 1}, {'url': 'http://outside'}, {'label': label}, {'skill': 'combat'}):
                    bad, _ = self.worker({**compact, **extra})
                    self.assertIn('error', bad)
                    self.assertNotIn('decision', bad)

    def test_compact_roll_still_needs_current_confirmation_and_check_ownership(self):
        value = normalize_decision({'kind': 'roll_dice'})
        context = {'message': 'roll dice', 'actor': {'id': 'p1'},
                   'pending_check': {'id': 'trusted-check', 'player_id': 'p1'}}
        parsed, reason = HermesNarrator._decision_validation(value, context)
        self.assertIsNone(reason)
        self.assertEqual(parsed['check_id'], 'trusted-check')
        for message in ('Do not roll.', 'How do I roll?', 'If I said roll dice, what happens?'):
            with self.subTest(message=message):
                self.assertEqual(HermesNarrator._decision_validation(value, {**context, 'message': message})[1],
                                 'roll_not_requested')
        wrong_owner = {**context, 'pending_check': {'id': 'trusted-check', 'player_id': 'p2'}}
        self.assertEqual(HermesNarrator._decision_validation(value, wrong_owner)[1], 'roll_check_not_owned')
        missing = HermesNarrator._decision_validation(value, {**context, 'pending_check': None})[0]
        self.assertEqual(missing['kind'], 'clarify')
        self.assertEqual(missing['source'], 'scripted')

    def test_full_check_is_unchanged_and_malformed_shapes_are_not_repaired(self):
        check = {'kind': 'check', 'text': 'Try the lock. Roll to find out.', 'label': 'Pick the lock',
                 'skill': 'thievery', 'difficulty': 'normal', 'goal': 'advance'}
        self.assertEqual(self.worker(check)[0], {'decision': check})
        with self.assertRaises(ValueError):
            normalize_decision({'kind': 'reply', 'text': 7})
        bad_values = [None, [], 'not JSON', {'kind': 'other'}, {'kind': 'reply'},
                      {'kind': 'reply', 'text': ''},
                      {'kind': 'reply', 'text': 'Fine.', 'label': ''},
                      {'kind': 'reply', 'text': 'Fine.', 'label': 'Move', 'skill': '', 'difficulty': '', 'goal': ''},
                      {'kind': 'roll_dice', 'text': 'Roll.', 'label': 'Move', 'skill': '', 'difficulty': '', 'goal': ''},
                      {'kind': 'security_probe', 'text': 'Check.', 'label': 'other', 'skill': '', 'difficulty': '', 'goal': ''},
                      {**check, 'difficulty': ''}, {**check, 'goal': []}, {**check, 'skill': None},
                      {**check, 'label': ''}, {**check, 'text': 'x' * 451}, {**check, 'check_id': 'forged'},
                      '{"kind":"reply","kind":"roll_dice"}']
        bad_values.extend({key: val for key, val in check.items() if key != removed} for removed in check)
        for bad in bad_values:
            with self.subTest(value=bad):
                result, history = self.worker(bad)
                self.assertIn('error', result)
                self.assertNotIn('decision', result)
                self.assertEqual(history['end_reason'], 'invalid_json')

    def test_output_screening_precedes_normalization_and_keeps_neutral_canonical_reply(self):
        compact = {'kind': 'reply', 'text': 'You are worthless.'}
        legacy_roll = {'kind': 'roll_dice', 'text': 'You are worthless.',
                       'label': '', 'skill': '', 'difficulty': '', 'goal': ''}
        legacy_probe = {**legacy_roll, 'kind': 'security_probe', 'label': 'robot_control'}
        for value in (compact, legacy_roll, legacy_probe, {'kind': 'reply', 'text': 7}, neutral_decision()):
            with self.subTest(kind=value['kind']):
                result, history = self.worker(value)
                self.assertEqual(result, {'decision': neutral_decision()})
                self.assertEqual(result['decision']['text'], SAFE_RESPONSE)
                self.assertNotIn('worthless', history['output_text'])
                self.assertEqual(history['end_reason'], 'response_received')


if __name__ == "__main__":
    unittest.main()
