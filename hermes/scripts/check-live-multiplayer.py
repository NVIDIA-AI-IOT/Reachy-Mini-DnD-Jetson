#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise real Hermes replies in isolated independent 2/3/5-player games; never use Reachy."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import Table
from engine import Encounter
from hermes import HermesNarrator


class ObservedNarrator:
    def __init__(self, narrator, report):
        self.narrator, self.report = narrator, report
        self.case = ''

    def health(self):
        return self.narrator.health()

    def invoke(self, task, context):
        started = time.monotonic()
        record = {'case': self.case, 'task': task, 'actor': context['actor']['name'],
                  'stage': context.get('stage_index'), 'source': 'error'}
        self.report['responses'].append(record)
        try:
            result = getattr(self.narrator, task)(context)
            diagnostic = json.loads(self.narrator.diagnostics_path.read_text().splitlines()[-1])
            record.update(source=result['source'], latency_ms=result['latency_ms'],
                          text=result['text'], kind=result.get('kind'), error=result.get('error'),
                          rejection_reason=diagnostic['rejection_reason'], raw_response=diagnostic['raw_response'])
            return result
        except Exception as exc:
            record.update(error=str(exc) or type(exc).__name__,
                          latency_ms=round((time.monotonic() - started) * 1000, 1))
            raise
        finally:
            print(json.dumps(record, ensure_ascii=False), flush=True)

    def narrate(self, context):
        return self.invoke('narrate', context)

    def interpret(self, context):
        return self.invoke('interpret', context)


def request(state, **values):
    return {key: state[key] for key in ('session_id', 'revision')} | {
        'player_id': state['current_player_id'], **values,
    }


def run_case(narrator, players, rolls, ending, conversation):
    name = f'{players}_players_{ending}'
    narrator.case = name
    dice = iter(rolls)
    table = Table(narrator=narrator, speech=None)
    table.game = Encounter(players, names=['Adi', 'Mira', 'Sol', 'Kai', 'Luna'][:players],
                           heroes=['fighter', 'rogue', 'wizard', 'fighter', 'rogue'][:players],
                           roller=lambda: next(dice))
    state = table.state()
    leads, health, positions = [], [3] * players, [0] * players
    expected_actor = '1'
    if conversation:
        for text, kind in [('What is happening here?', 'reply'), ('adaasdasd', 'clarify')]:
            before = state
            state = table.message(request(state, text=text))
            assert state['pending_check'] is None and state['last_roll'] is None, (name, text)
            assert state['players'] == before['players'], (name, text, 'chat mutated heroes')
            assert (state['hp'], state['turn'], state['current_player_id']) == (
                before['hp'], before['turn'], before['current_player_id']), (name, text)
            assert state['messages'][-1]['kind'] == kind, (name, text, state['messages'][-1])
        state = table.message(request(state, text='I wedge my shield under the gate and force it open.'))
        assert state['pending_check'] and state['last_roll'] is None, (name, 'custom plan not offered')
        assert state['pending_check']['skill'] in ('combat', 'athletics'), state['pending_check']
        assert state['messages'][-1]['source'] == 'hermes', (name, 'custom check used fallback')
    for index, roll in enumerate(rolls):
        assert not state['busy'] and state['status'] == 'active', (name, index)
        actor = state['current_player_id']
        actor_index = int(actor) - 1
        leads.append(actor)
        assert actor == expected_actor, (name, leads, expected_actor)
        assert (state['hp'], state['turn']) == (health[actor_index], positions[actor_index]), (name, actor)
        if state['pending_check'] is None:
            choices = state['choices']
            action = (next(x for x in choices if x['id'] == 'flee')
                      if ending == 'escape' and positions[actor_index] == 4 else None)
            action = action or next((x for x in choices if x['id'] == 'cast_spell'), None)
            action = action or next(x for x in choices if x['id'] not in ('flee', 'question', 'trust'))
            state = table.suggestion(request(state, action_id=action['id']))
        untouched = [dict(p) for p in state['players']]
        state = table.roll(request(state, check_id=state['pending_check']['id']))
        assert state['last_roll']['d20'] == roll, (name, state['last_roll'])
        assert state['action_count'] == index + 1 and not state['busy'], (name, index)
        success = state['last_roll']['success']
        health[actor_index] -= int(not success)
        positions[actor_index] += int(success)
        assert [p['hp'] for p in state['players']] == health, (name, 'damage leaked across heroes')
        assert [p['journey_stage'] for p in state['players']] == positions, (name, 'movement leaked across heroes')
        for hero_index, hero in enumerate(state['players']):
            if hero_index != actor_index:
                for key in ('hp', 'journey_stage', 'status', 'spells_left', 'attempts'):
                    assert hero.get(key) == untouched[hero_index].get(key), (name, 'waiting hero changed', key)
        active = [p['id'] for p in state['players'] if p['status'] == 'active']
        if active:
            expected_actor = next(str((actor_index + offset) % players + 1)
                                  for offset in range(1, players + 1)
                                  if str((actor_index + offset) % players + 1) in active)
            assert state['current_player_id'] == expected_actor, (name, index, active)
        else:
            assert state['current_player_id'] is None, (name, 'finished actor retained turn')
    assert state['status'] == 'complete' and state['journey']['ending'] == ending, (name, state['journey'])
    assert [p['status'] for p in state['players']] == [ending] * players, (name, state['players'])
    assert state['journey']['treasure_recovered'] == (ending == 'victory'), name
    assert state['current_player_id'] is None and state['pending_check'] is None, name
    if players >= 3:
        assert state['players'][2]['spells_left'] == 0, (name, 'wizard spell not spent')
    return {'name': name, 'passed': True, 'leads': leads, 'ending': ending,
            'hero_hp': health, 'positions': positions, 'winner_ids': state['winner_ids']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'runtime/multiplayer-hermes-check.json')
    parser.add_argument('--case', action='append', choices=('2_players_victory', '3_players_escape', '3_players_retreat', '5_players_victory'), help='Run only a named scenario; may be repeated.')
    args = parser.parse_args()
    report = {'timestamp': datetime.now(timezone.utc).isoformat(), 'isolated_games': True,
              'robot_audio': False, 'passed': False, 'cases': [], 'responses': []}
    try:
        narrator = HermesNarrator()
        report['model'] = narrator.health()
        if not report['model']['available']:
            raise RuntimeError('The configured local Hermes model is unavailable; start it before this optional check.')
        with tempfile.TemporaryDirectory(prefix='dnd-multiplayer-hermes-') as folder:
            narrator.diagnostics_path = Path(folder) / 'diagnostics.jsonl'
            observed = ObservedNarrator(narrator, report)
            for players, rolls, ending, conversation in (
                (2, [20, 1] + [20] * 9, 'victory', True),
                (3, [20] * 12 + [1, 20, 20, 20], 'escape', True),
                (3, [1] * 9, 'retreat', False),
                (5, [1] + [20] * 25, 'victory', False),
            ):
                if not args.case or f'{players}_players_{ending}' in args.case:
                    case = run_case(observed, players, rolls, ending, conversation)
                    responses = [r for r in report['responses'] if r['case'] == case['name']]
                    assert len(responses) == len(rolls) + (3 if conversation else 0), (case['name'], 'missing model responses')
                    report['cases'].append(case)
        report['passed'] = all(r['source'] == 'hermes' for r in report['responses'])
    except Exception as exc:
        report['error'] = str(exc) or type(exc).__name__
    finally:
        times = sorted(r['latency_ms'] for r in report['responses'])
        report['summary'] = {
            'responses': len(times),
            'fallbacks': sum(r['source'] != 'hermes' for r in report['responses']),
            'median_ms': round(statistics.median(times), 1) if times else None,
            'max_ms': max(times) if times else None,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k:v for k,v in report.items() if k != 'responses'}, ensure_ascii=False), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
