# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Content checks at protocol boundaries; no model call or game-state mutation."""
from __future__ import annotations

import json
from dataclasses import replace

from guardrails.content import GuardResult, POLICY_VERSION, SAFE_RESPONSE, guard_text


def evidence(result):
    return {'blocked': True, 'policy': POLICY_VERSION,
            'reason_codes': list(result.reason_codes)}


def neutral_decision():
    # Keep the strict decision schema valid, but never offer an action or roll.
    return {'kind': 'reply', 'text': SAFE_RESPONSE, 'label': '',
            'skill': '', 'difficulty': '', 'goal': ''}


def guard_model_text(raw, *, structured=False, boundary='model'):
    """Decode structured output before checking escaped text and action labels."""
    if structured and isinstance(raw, str):
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            value = None  # Existing grammar/decision validation handles malformed JSON.
        if isinstance(value, dict):
            for field in ('text', 'label'):
                if field in value:
                    # Empty labels are required for replies; the prose must be nonempty.
                    if field == 'label' and value[field] == '':
                        continue
                    checked = guard_text(value[field], boundary=boundary)
                    if checked.blocked:
                        return replace(checked, text=json.dumps(neutral_decision(), ensure_ascii=False))
    checked = guard_text(raw, boundary=boundary)
    if structured and checked.blocked:
        return replace(checked, text=json.dumps(neutral_decision(), ensure_ascii=False))
    return checked


def moderate_completion(result, *, structured=False):
    """Only assistant text crosses the trusted bridge. Drop hidden alternate prose."""
    if not isinstance(result, dict) or not isinstance(result.get('choices'), list) or not result['choices']:
        raise ValueError('Invalid completion envelope')
    choices, blocked = [], []
    for choice in result['choices']:
        if not isinstance(choice, dict) or not isinstance(choice.get('message'), dict):
            raise ValueError('Invalid completion choice')
        message = choice['message']
        if message.get('role') != 'assistant' or not isinstance(message.get('content'), str):
            raise ValueError('Expected assistant text')
        checked = guard_model_text(message['content'], structured=structured, boundary='bridge_model')
        # Tools, reasoning and logprobs are not part of the approved text contract.
        clean = {key: choice[key] for key in ('index', 'finish_reason') if key in choice}
        clean['message'] = {'role': 'assistant', 'content': checked.text}
        choices.append(clean)
        if checked.blocked:
            blocked.append(checked)
    clean_result = {key: result[key] for key in ('id', 'object', 'created', 'model', 'usage') if key in result}
    clean_result['choices'] = choices
    if blocked:
        clean_result['content_guard'] = evidence(blocked[0])
    return clean_result


def moderate_decision(decision):
    """A blocked proposal cannot create or replace a pending check."""
    if not isinstance(decision, dict):
        return decision  # Authoritative engine rejects malformed decisions.
    for field in ('text', 'label'):
        if field in decision and not (field == 'label' and decision[field] == ''):
            checked = guard_text(decision[field], boundary='game_decision')
            if checked.blocked:
                return {'kind': 'reply', 'text': checked.text, 'source': 'scripted',
                        'latency_ms': decision.get('latency_ms', 0), 'content_guard': evidence(checked)}
    return decision
