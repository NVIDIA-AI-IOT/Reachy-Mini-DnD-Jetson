#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Finite functional check with real Hermes/model and isolated game/history.

No public adventure, speech, robot, policy change or model benchmark is used.
Run inside the sandbox to also exercise its existing bridge boundary.
"""
import argparse
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import Table
from engine import Encounter
from hermes import HermesNarrator


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'runtime/chat-roll-live-check.json')
    args = parser.parse_args()
    report = {'passed': False, 'isolated_adventures': True, 'real_model': True, 'cases': []}
    try:
        with tempfile.TemporaryDirectory(prefix='reachy-chat-roll-') as temp:
            narrator = HermesNarrator()
            narrator.history_path = Path(temp) / 'hermes/state.db'
            narrator.diagnostics_path = Path(temp) / 'diagnostics.jsonl'
            if not narrator.health()['available']:
                raise RuntimeError('Configured Hermes/model must be available')
            report['model'] = narrator.model
            try:
                for text, offered, should_roll in [('roll dice', True, True), ('rol dice', True, True),
                                                    ('How do I roll dice?', True, False),
                                                    ('do not roll dice', True, False),
                                                    ('roll dice', False, False)]:
                    table = Table(narrator)
                    table.game = Encounter(2, heroes=['fighter', 'rogue'])
                    if offered:
                        state = table.state()
                        table.suggestion({'session_id': state['session_id'], 'revision': state['revision'],
                                          'player_id': '1', 'action_id': 'shield'})
                    before = table.state()
                    state = table.message({'session_id': before['session_id'], 'revision': before['revision'],
                                           'player_id': '1', 'text': text})
                    case = {'message': text, 'pending_check_offered': offered, 'expected_roll': should_roll,
                            'action_count': state['action_count'], 'last_roll': state['last_roll'],
                            'reply': state['messages'][-1]['text'], 'passed': False}
                    report['cases'].append(case)
                    assert not state['busy'], 'Request left game busy'
                    if should_roll:
                        assert state['action_count'] == 1 and state['last_roll']['tool'] == 'roll_dice', 'Model did not execute the pending dice tool'
                        assert 1 <= state['last_roll']['d20'] <= 20, 'Result is not a real d20'
                        assert state['pending_check'] is None and state['current_player_id'] == '2', 'Check/turn not resolved'
                        dice = [m for m in state['messages'] if m.get('name') == 'Dice']
                        assert len(dice) == 1 and dice[0]['tool']['name'] == 'roll_dice', 'Missing executed-tool evidence'
                    else:
                        for key in ('players', 'current_player_id', 'pending_check', 'action_count', 'last_roll', 'scene'):
                            assert state[key] == before[key], 'Non-roll request changed ' + key
                    case['passed'] = True
                    narrator.end_adventure(table.game.session_id, 'reset')
                report['passed'] = True
            finally:
                narrator.close()
                if narrator.diagnostics_path.is_file():
                    report['decisions'] = [json.loads(line) for line in narrator.diagnostics_path.read_text().splitlines()]
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps({'passed': report['passed'], 'cases': len(report['cases']), 'output': str(args.output)}))


if __name__ == '__main__':
    main()
