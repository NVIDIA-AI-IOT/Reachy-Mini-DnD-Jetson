# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A failed model call must never become a passing live-quality report."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_conversation import ConversationNarrator

_spec = importlib.util.spec_from_file_location(
    'live_multiplayer', Path(__file__).resolve().parents[1] / 'hermes/scripts/check-live-multiplayer.py')
live = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(live)


class LiveReportTests(unittest.TestCase):
    def test_live_scenarios_follow_individual_retries_and_escape_without_hardware(self):
        for players, dice, ending, expected_hp in (
                (2, [20, 1] + [20] * 9, 'victory', [3, 2]),
                (3, [20] * 12 + [1, 20, 20, 20], 'escape', [2, 3, 3]),
                (3, [1] * 9, 'retreat', [0, 0, 0]),
                (5, [1] + [20] * 25, 'victory', [2, 3, 3, 3, 3])):
            with self.subTest(players=players, ending=ending):
                narrator = ConversationNarrator()
                result = live.run_case(narrator, players, dice, ending, False)
                self.assertTrue(result['passed'])
                self.assertEqual(result['ending'], ending)
                self.assertEqual(result['hero_hp'], expected_hp)
                self.assertEqual(result['positions'], [0 if ending == 'retreat' else 5] * players)
                self.assertEqual(len(narrator.narrations), len(dice))
                if ending == 'victory':
                    self.assertTrue(result['winner_ids'])
                    injured = '2' if players == 2 else '1'
                    self.assertNotIn(injured, result['winner_ids'])
                else:
                    self.assertEqual(result['winner_ids'], [])

    def test_every_model_call_is_accounted_for_even_when_the_table_falls_back(self):
        for mode in ('healthy', 'worker_error', 'missing_diagnostic'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                class Narrator:
                    def health(self):
                        return {'available': True, 'mode': 'hermes'}

                    def narrate(self, context):
                        if mode == 'worker_error':
                            raise RuntimeError('Test worker failed')
                        if mode == 'healthy':
                            self.diagnostics_path.write_text(json.dumps({
                                'rejection_reason': None, 'raw_response': context['fallback_text'],
                            }) + '\n')
                        return {'text': context['fallback_text'], 'source': 'hermes', 'latency_ms': 1}

                output = Path(folder) / 'report.json'
                with patch.object(live, 'HermesNarrator', Narrator), \
                     patch('sys.argv', ['check-live-multiplayer.py', '--case', '3_players_retreat', '--output', str(output)]), \
                     patch('app.logging.exception'), contextlib.redirect_stdout(io.StringIO()):
                    code = live.main()
                report = json.loads(output.read_text())
                self.assertEqual(len(report['responses']), 9)
                self.assertEqual(report['cases'][0]['ending'], 'retreat')
                self.assertEqual(report['cases'][0]['hero_hp'], [0, 0, 0])
                self.assertEqual(code, 0 if mode == 'healthy' else 1)
                self.assertEqual(report['passed'], mode == 'healthy')
                self.assertEqual(report['summary']['fallbacks'], 0 if mode == 'healthy' else 9)
                self.assertTrue(all(r['source'] == ('hermes' if mode == 'healthy' else 'error')
                                    for r in report['responses']))


if __name__ == '__main__':
    unittest.main()
