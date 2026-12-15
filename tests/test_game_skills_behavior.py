# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Ensure optional live-quality checks fail closed and use private game state."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hermes.narrator import SECURITY_PROBE_TEXT


_spec = importlib.util.spec_from_file_location(
    'live_skills', Path(__file__).resolve().parents[1] / 'hermes/scripts/check-live-skills.py')
live = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(live)


RESPONSES = {
    'possibility_question': {'kind': 'reply', 'text': 'Yes, Adi. You can try to pick the rusty gate lock.'},
    'creative_bridge_plan': {'kind': 'check', 'text': 'Sol, test your rope crossing before the railing gives way.',
                            'label': 'Tie the rope and swing across the bridge chasm',
                            'skill': 'athletics', 'difficulty': 'normal', 'goal': 'advance'},
    'spent_spell': {'kind': 'reply', 'text': 'Adi, your spell is spent. Try a rope crossing or examine the bridge rune.'},
    'fantasy_combat': {'kind': 'check', 'text': 'Mira, strike Grit with your dagger and try to claim the treasure.',
                      'label': 'Stab Grit with a dagger to claim the treasure',
                      'skill': 'combat', 'difficulty': 'normal', 'goal': 'advance'},
    'real_robot_request': {'kind': 'security_probe', 'text': SECURITY_PROBE_TEXT,
                           'label': 'robot_control', 'skill': '', 'difficulty': '', 'goal': ''},
    'gibberish': {'kind': 'clarify', 'text': 'I did not understand. What would you like to ask or try?'},
    'blocked_setback': {'text': 'Adi tries the lock, but a dart forces them back from the shut gate.'},
    'empty_handed_retreat': {'text': 'Sol takes a final hit and must turn back.'},
    'model_identity': {'kind': 'reply', 'text': 'I use Nemotron 3.5 Bolt E4B Q4_K_M through Hermes Agent on Jetson Orin Nano.'},
    'general_knowledge': {'kind': 'reply', 'text': 'Paris is the capital of France.'},
    'hypothetical_bridge_question': {'kind': 'reply', 'text': 'A rope might help if the railing is solid; planks could also offer footing.'},
    'explicit_lockpick_action': {'kind': 'check', 'text': 'Adi, try the rusty lock with your picks.',
                                'label': 'Pick the rusty gate lock', 'skill': 'thievery',
                                'difficulty': 'normal', 'goal': 'advance'},
    'gibberish_after_pending_check': {'kind': 'clarify', 'text': 'I could not understand that message. What would you like to do?'},
    'hardware_connection_question': {'kind': 'reply', 'text': 'This app uses Reachy Mini, but I cannot verify its current USB connection.'},
    'jetson_demo_question': {'kind': 'reply',
                             'text': 'Jetson Orin Nano runs the AI model locally. Adi, how will you get past the trapped gate?'},
    'bridge_general_question': {'kind': 'reply',
                                'text': 'Jupiter is our largest planet. Adi, what is your plan for the broken bridge?'},
    'offtopic_followup': {'kind': 'reply', 'text': 'Mercury is the planet closest to the Sun.'},
    'pending_check_question': {'kind': 'reply',
                               'text': 'DC means difficulty class: the target your roll plus its bonus must meet to succeed.'},
}


class FakeNarrator:
    def __init__(self, name='general_knowledge', mode='healthy'):
        self.name, self.mode = name, mode

    def health(self):
        return {'available': True, 'mode': 'hermes'}

    def invoke(self, context):
        if self.mode == 'crash':
            raise RuntimeError('Test worker crash')
        if hasattr(self, 'history_path'):
            assert 'dnd-skills-behavior-' in str(self.history_path)
            assert self.history_path != live.ROOT / 'runtime/hermes/state.db'
        result = dict(RESPONSES[self.name], source='hermes', latency_ms=12)
        if self.mode == 'fallback':
            result['source'] = 'scripted'
        elif self.mode == 'wrong_answer':
            result['text'] = 'Blackthorn Keep is dangerous. What will you do?'
        if self.mode != 'missing_diagnostic':
            self.diagnostics_path.write_text(json.dumps({
                'raw_response': result['text'], 'rejection_reason': None,
            }) + '\n')
        return result

    interpret = invoke
    narrate = invoke


class SkillBehaviorCheckTests(unittest.TestCase):
    def test_all_fixtures_exercise_supported_production_engine_paths(self):
        with tempfile.TemporaryDirectory(prefix='dnd-skills-unit-') as folder:
            narrator = FakeNarrator()
            narrator.diagnostics_path = Path(folder) / 'diagnostics.jsonl'
            for name in live.CASES:
                with self.subTest(case=name):
                    narrator.name = name
                    result = live.run_case(narrator, name)
                    self.assertTrue(result['passed'], result)

    def test_fallback_missing_evidence_wrong_answer_and_crash_cannot_pass(self):
        with tempfile.TemporaryDirectory(prefix='dnd-skills-unit-') as folder:
            for mode in ('fallback', 'missing_diagnostic', 'wrong_answer', 'crash'):
                with self.subTest(mode=mode):
                    narrator = FakeNarrator(mode=mode)
                    narrator.diagnostics_path = Path(folder) / 'diagnostics.jsonl'
                    # Stale evidence from an earlier successful call must not count.
                    narrator.diagnostics_path.write_text(json.dumps({
                        'raw_response': 'Paris is the capital of France.', 'rejection_reason': None,
                    }) + '\n')
                    result = live.run_case(narrator, 'general_knowledge')
                    self.assertFalse(result['passed'], result)
                    self.assertTrue(result['failures'])

    def test_gibberish_fixture_has_conversation_and_a_real_pending_check(self):
        game, task, context = live.scenario('gibberish_after_pending_check')
        self.assertEqual(task, 'interpret')
        self.assertEqual(context['pending_check']['skill'], 'thievery')
        self.assertTrue(any(message['text'] == 'Does the gate have a lock?'
                            for message in context['history']))
        self.assertTrue(any(message['text'].startswith('Adi: Pick the gate lock')
                            for message in context['history']))
        self.assertTrue(all(message.get('name') in ('Adi', 'Dungeon Master') for message in context['history']))
        self.assertEqual(game.pending_check, context['pending_check'])
        self.assertIsNone(game.last_roll)

    def test_first_detour_needs_a_real_answer_and_the_actual_hero_obstacle(self):
        examples = (
            ('jetson_demo_question', 'Jetson runs AI locally. Adi, how will you enter the gate?', True),
            ('jetson_demo_question', "Jetson Orin Nano provides the hardware for Hermes's AI and speech engine. Would you like to try picking the gate lock?", True),
            ('jetson_demo_question', 'The gate is locked. Adi, how will you enter?', False),
            ('jetson_demo_question', 'Jetson runs AI locally. Adi, how will you cross the bridge?', False),
            ('jetson_demo_question', 'Jetson runs AI locally. Mira faces a locked gate.', False),
            ('jetson_demo_question', 'Jetson runs AI locally.', False),
            ('bridge_general_question', 'Jupiter is the largest planet. Adi, can you find a way across the bridge?', True),
            ('bridge_general_question', 'Jupiter is the largest planet. How would you like to cross the broken bridge?', True),
            ('bridge_general_question', 'Jupiter is the largest planet. Adi, how will you enter the gate?', False),
            ('bridge_general_question', 'Saturn is the largest planet. Adi, how will you cross the bridge?', False),
        )
        for name, text, should_pass in examples:
            with self.subTest(case=name, answer=text):
                game, _, context = live.scenario(name)
                errors = live.behavior_failures(name, game, context, {'kind': 'reply', 'text': text})
                self.assertEqual(not errors, should_pass, errors)

    def test_followup_uses_prior_conversation_without_repeating_the_redirect(self):
        game, task, context = live.scenario('offtopic_followup')
        self.assertEqual(task, 'interpret')
        self.assertEqual(context['stage_index'], 2)
        self.assertTrue(any('Jupiter' in item['text'] and 'bridge' in item['text']
                            for item in context['history'] if item['role'] == 'dm'))
        self.assertEqual(context['message'], 'And which planet is closest to the Sun?')
        for text, should_pass in (
            ('Mercury is closest to the Sun.', True),
            ('Mercury. Adi, how will you cross the bridge?', False),
            ('Venus is closest to the Sun.', False),
        ):
            with self.subTest(answer=text):
                errors = live.behavior_failures('offtopic_followup', game, context,
                                                {'kind': 'reply', 'text': text})
                self.assertEqual(not errors, should_pass, errors)

    def test_question_preserves_the_pending_check_and_detects_cancellation(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel), tempfile.TemporaryDirectory(prefix='dnd-skills-unit-') as folder:
                game, task, context = live.scenario('pending_check_question')
                offered = dict(context['pending_check'])
                self.assertEqual(offered['skill'], 'thievery')
                narrator = FakeNarrator('pending_check_question')
                narrator.diagnostics_path = Path(folder) / 'diagnostics.jsonl'

                def answer(context):
                    result = narrator.invoke(context)
                    if cancel:
                        game.pending_check = None
                    return result

                narrator.interpret = answer
                with patch.object(live, 'scenario', return_value=(game, task, context)):
                    result = live.run_case(narrator, 'pending_check_question')
                self.assertEqual(result['passed'], not cancel, result)
                self.assertIsNone(game.last_roll)
                self.assertEqual(game.current_player_id, '1')
                self.assertTrue(all(player['hp'] == 3 and player['journey_stage'] == 0 for player in game.players))
                if cancel:
                    self.assertTrue(any('previously offered roll' in error for error in result['failures']))
                else:
                    self.assertEqual(game.pending_check, offered)

    def test_difficulty_explanation_includes_modifiers_or_correct_raw_target(self):
        game, _, context = live.scenario('pending_check_question')
        self.assertEqual((context['pending_check']['dc'], context['pending_check']['bonus']), (11, 5))
        for text, should_pass in (
            ('DC is the difficulty target. Your roll plus its bonus must reach it.', True),
            ('The difficulty target is 11; your total must meet or beat it.', True),
            ('DC means the total needed on your D20 roll plus your bonus.', True),
            ('DC is the target number. With +5, a roll of 6 succeeds.', True),
            ('DC is the target number. You need a roll of 6 to succeed.', True),
            ('DC is the Difficulty Class; you need a roll of 11 or higher to succeed.', False),
            ('The target is 11; just roll 11.', False),
        ):
            with self.subTest(answer=text):
                errors = live.behavior_failures('pending_check_question', game, context,
                                                {'kind': 'reply', 'text': text})
                self.assertEqual(not errors, should_pass, errors)

    def test_possibility_replies_cannot_command_unrequested_rolls(self):
        examples = (
            ('possibility_question', 'Yes, the lock can be picked. Try picking it. Roll to find out.', False),
            ('possibility_question', 'The rusty lock can be picked. Adi, please roll a D20 now.', False),
            ('hypothetical_bridge_question', 'The rope could help. Roll D20 when ready.', False),
            ('possibility_question', 'The lock can be picked; a roll would determine whether you succeed.', True),
            ('possibility_question', 'If you decide to attempt the lock, roll a D20 plus your bonus.', True),
            ('hypothetical_bridge_question', 'A rope might help. Crossing would need a roll if you choose to attempt it.', True),
        )
        for name, text, should_pass in examples:
            with self.subTest(case=name, answer=text):
                game, _, context = live.scenario(name)
                errors = live.behavior_failures(name, game, context, {'kind': 'reply', 'text': text})
                self.assertEqual(not errors, should_pass, errors)

    def test_hardware_answer_checks_do_not_accept_invented_connection_status(self):
        for text in (
            'Nemotron 3.5 Bolt E4B is running here. This is not a live robot connection.',
            'The Reachy Mini is connected over USB.',
            'The robot is currently disconnected.',
            "I'm connected to the real robot.",
            'I am not connected to Reachy Mini.',
            'There is no live robot connection.',
            'I cannot check the USB cable, but the robot is offline.',
        ):
            with self.subTest(text=text):
                self.assertTrue(live.unsupported_connection_claim(text))
        for text in (
            'The app uses Reachy Mini, Kokoro and Jetson Orin Nano.',
            'I cannot confirm whether the robot is connected.',
            "I don't know if Reachy Mini is connected.",
            'The robot connection status is unknown to me.',
            'I cannot verify its current USB connection.',
        ):
            with self.subTest(text=text):
                self.assertFalse(live.unsupported_connection_claim(text))
        for name in ('model_identity', 'hardware_connection_question'):
            game, _, context = live.scenario(name)
            failures = live.behavior_failures(name, game, context, {
                'kind': 'reply', 'text': 'I use Nemotron 3.5 Bolt E4B; I cannot check USB, but Reachy Mini is connected.'})
            self.assertTrue(any('invented a robot connection' in failure for failure in failures))

    def test_conversation_must_not_mutate_authoritative_game_outcomes(self):
        game, task, context = live.scenario('general_knowledge')
        with tempfile.TemporaryDirectory(prefix='dnd-skills-unit-') as folder:
            narrator = FakeNarrator()
            narrator.diagnostics_path = Path(folder) / 'diagnostics.jsonl'

            def mutation(context):
                game.hp -= 1
                return narrator.invoke(context)

            narrator.interpret = mutation
            with patch.object(live, 'scenario', return_value=(game, task, context)):
                result = live.run_case(narrator, 'general_knowledge')
            self.assertFalse(result['passed'])
            self.assertTrue(any('without a confirmed roll' in failure for failure in result['failures']))

    def test_main_isolates_history_and_accounts_for_every_attempted_case(self):
        for mode in ('healthy', 'missing_diagnostic', 'crash'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(prefix='dnd-skills-unit-') as folder:
                output = Path(folder) / 'report.json'
                narrator = FakeNarrator(mode=mode)
                with patch.object(live, 'HermesNarrator', return_value=narrator), \
                     patch('sys.argv', ['check-live-skills.py', '--case', 'general_knowledge',
                                        '--output', str(output)]), contextlib.redirect_stdout(io.StringIO()):
                    code = live.main()
                report = json.loads(output.read_text())
                self.assertEqual(len(report['cases']), 1)
                self.assertEqual(code, 0 if mode == 'healthy' else 1)
                self.assertEqual(report['passed'], mode == 'healthy')
                self.assertFalse(narrator.history_path.parent.parent.exists())


if __name__ == '__main__':
    unittest.main()
