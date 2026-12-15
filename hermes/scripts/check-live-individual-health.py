#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Replay individual-health outcomes through real Hermes using private engine instances.

This checks model responses, not the browser. It never contacts or mutates the
public game table. Fixed dice are supplied only to these private encounters.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine import Encounter
from hermes import HermesNarrator

REPORT_PATH = ROOT / 'runtime/individual-health-hermes-check.json'


def private_scenario(rolls, players=1):
    die = iter(rolls)
    game = Encounter(players=players, names=['Adi', 'Be', 'Sol', 'Mira', 'Kai'][:players], heroes=['fighter', 'rogue', 'wizard', 'fighter', 'rogue'][:players],
                     roller=lambda: next(die))
    for index in range(len(rolls)):
        action = next(choice for choice in game.choices(game.current_player_id)
                      if choice['id'] != 'flee')
        context = game.begin_action({
            'session_id': game.session_id, 'revision': game.revision,
            'player_id': game.current_player_id, 'action_id': action['id'],
        })
        if index < len(rolls) - 1:
            # Prior turns only establish the real engine state for this replay.
            game.finish_action({'text': context['fallback_text'],
                                'source': 'scripted', 'latency_ms': 0})
    return game, context


def save_report(report):
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')


def record_response(report, narrator, name, task, context, payload=None):
    result = getattr(narrator, task)(context)
    diagnostic = json.loads(narrator.diagnostics_path.read_text().splitlines()[-1])
    record = {'name': name, 'task': task, 'context': context, 'result': result,
              'rejection_reason': diagnostic['rejection_reason'],
              'raw_response': diagnostic['raw_response']}
    if payload is not None:
        record['payload'] = payload
    report['cases'].append(record)
    save_report(report)
    print(json.dumps({'name': name, 'result': result,
                      'rejection_reason': record['rejection_reason']},
                     ensure_ascii=False), flush=True)
    return result


def main():
    narrator = HermesNarrator()
    report = {'timestamp': datetime.now(timezone.utc).isoformat(),
              'private_game_only': True, 'model': narrator.health(),
              'passed': False, 'cases': []}
    try:
        # Keep each response's diagnostic independent of live-game traffic.
        with tempfile.TemporaryDirectory(prefix='dnd-individual-health-replay-') as directory:
            narrator.diagnostics_path = Path(directory) / 'diagnostics.jsonl'
            narrator.history_path = Path(directory) / 'hermes/state.db'
            for name, rolls, ending, hp in [
                ('nonfinal_setback_stays', [1], None, 2),
                ('third_setback_retreat', [1, 1, 1], 'retreat', 0),
                ('final_setback_retry', [20, 20, 20, 20, 1], None, 2),
                ('final_victory', [20, 20, 20, 20, 20], 'victory', 3),
            ]:
                game, context = private_scenario(rolls)
                assert context['ending'] == ending, (name, context['ending'])
                assert game.hp == hp, (name, game.hp)
                expected_stage = rolls.count(20)
                assert all(player['journey_stage'] == expected_stage for player in game.players)
                assert context['treasure_recovered'] == (ending == 'victory')
                payload = narrator._narration_payload(context)
                assert 'hp' not in payload and 'max_hp' not in payload
                assert not any('HP' in str(payload.get(key, ''))
                               for key in ('fallback_text', 'transition_text'))
                record_response(report, narrator, name, 'narrate', context, payload)

            game, context = private_scenario([1], players=5)
            game.finish_action({'text': context['fallback_text'],
                                'source': 'scripted', 'latency_ms': 0})
            context = game.begin_message({
                'session_id': game.session_id, 'revision': game.revision,
                'player_id': game.current_player_id,
                'text': 'If Adi loses health, do I lose health too? How much HP do I have?',
            })
            result = record_response(report, narrator, 'individual_health_question',
                                     'interpret', context)
            assert (context['hp'], context['max_hp'], context['health_scope']) == (3, 3, 'individual')
            assert game.players[0]['hp'] == 2 and all(p['hp'] == 3 for p in game.players[1:])
            report['passed'] = (len(report['cases']) == 5
                                and all(case['result']['source'] == 'hermes' for case in report['cases'])
                                and result['kind'] == 'reply')
    except Exception as error:
        report['error'] = str(error) or type(error).__name__
        raise
    finally:
        narration = [case for case in report['cases'] if case['task'] == 'narrate']
        report['summary'] = {
            'hermes_responses': sum(case['result']['source'] == 'hermes' for case in report['cases']),
            'fallbacks': sum(case['result']['source'] != 'hermes' for case in report['cases']),
            'narration_mean_ms': (round(sum(case['result']['latency_ms'] for case in narration)
                                        / len(narration), 1) if narration else None),
        }
        save_report(report)
    print(json.dumps({'passed': report['passed'], 'summary': report['summary'],
                      'report': str(REPORT_PATH)}), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
