# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""One bounded Hermes turn. stdout is a small JSON response, never agent logs."""
from __future__ import annotations

import contextlib
import json
import logging
import os
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen

from hermes.session_history import BackgroundHistory, RequestHistory
from hermes.game_skills import load_prompt
from hermes.narrator import ROLL_DICE_TEXT, SECURITY_PROBE_TEXT, SKILLS
from guardrails.output import guard_model_text


def _decision_branch(kinds, fields):
    properties = {"kind": {"type": "string", "enum": kinds}, **fields}
    return {
        "type": "object", "additionalProperties": False,
        "required": list(properties), "properties": properties,
    }


_DECISION_TEXT = {"type": "string", "minLength": 1, "maxLength": 450}
# Generate only fields needed for this decision. The worker restores the stable
# application shape; the engine still validates intent and owns every roll/DC.
# llama.cpp supports anyOf directly; if/then constraints are not relied upon.
DECISION_SCHEMA = {
    "anyOf": [
        _decision_branch(["check"], {
            "text": _DECISION_TEXT,
            "label": {"type": "string", "minLength": 1, "maxLength": 120},
            "skill": {"type": "string", "enum": ["athletics", "combat", "stealth", "thievery", "arcana", "spell", "persuasion", "deception", "perception", "survival", "trust", "ward"]},
            "difficulty": {"type": "string", "enum": ["easy", "normal", "hard"]},
            "goal": {"type": "string", "enum": ["advance", "escape"]},
        }),
        _decision_branch(["reply", "clarify"], {"text": _DECISION_TEXT}),
        _decision_branch(["roll_dice"], {}),
        _decision_branch(["security_probe"], {}),
    ],
}


def normalize_decision(value):
    """Restore only exact compact or legacy shapes; never infer an action.

    This handles the wire format, not permission. Player confirmation, pending
    check ownership and resource validation remain in the narrator/engine.
    Canonical replies from the output guard are accepted through the legacy
    shape, so a screened action remains a neutral reply.
    """
    if not isinstance(value, dict) or value.get('kind') not in (
            'reply', 'clarify', 'check', 'roll_dice', 'security_probe'):
        raise ValueError('Invalid decision kind')
    kind = value['kind']
    action_fields = ('label', 'skill', 'difficulty', 'goal')
    canonical_keys = {'kind', 'text', *action_fields}
    compact_keys = {'kind', 'text'} if kind in ('reply', 'clarify') else {'kind'}
    keys = set(value)
    if keys != canonical_keys and (kind == 'check' or keys != compact_keys):
        raise ValueError('Invalid decision fields')
    if 'text' in value and (not isinstance(value['text'], str)
                           or not value['text'].strip() or len(value['text']) > 450):
        raise ValueError('Invalid decision text')
    if kind == 'check':
        if (not isinstance(value['label'], str) or not value['label'].strip()
                or len(value['label']) > 120 or not isinstance(value['skill'], str)
                or value['skill'] not in SKILLS or value['difficulty'] not in ('easy', 'normal', 'hard')
                or value['goal'] not in ('advance', 'escape')):
            raise ValueError('Invalid check fields')
        return dict(value)
    fields = dict.fromkeys(action_fields, '')
    if kind == 'security_probe':
        fields['label'] = 'robot_control'
    if keys == canonical_keys and any(value[key] != expected for key, expected in fields.items()):
        raise ValueError('Invalid non-check parameters')
    text = (ROLL_DICE_TEXT if kind == 'roll_dice' else
            SECURITY_PROBE_TEXT if kind == 'security_probe' else value['text'])
    return {'kind': kind, 'text': text, **fields}


def _decision_object(pairs):
    if len(pairs) != len({key for key, _ in pairs}):
        raise ValueError('Duplicate decision field')
    return dict(pairs)


def _new_agent(agent_type, prompt, *, interpreting):
    """Construct one isolated, bounded agent; never start a conversation here."""
    overrides = {
        "temperature": 0.0 if interpreting else 0.35,
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
    }
    if interpreting:
        overrides["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "dungeon_master_decision", "strict": True, "schema": DECISION_SCHEMA},
        }
    agent = agent_type(
        base_url=os.environ["DND_MODEL_URL"], api_key=os.environ.get("DND_MODEL_API_KEY", "local-no-key"),
        provider="custom", api_mode="chat_completions",
        model=os.environ["DND_MODEL_NAME"], enabled_toolsets=[],
        max_iterations=1, max_tokens=180 if interpreting else 80, quiet_mode=True,
        save_trajectories=False, verbose_logging=False,
        skip_context_files=True, load_soul_identity=False,
        skip_memory=True, skip_background_review=True,
        reasoning_config={"enabled": False, "effort": "none"},
        request_overrides=overrides,
    )
    try:
        agent._disable_streaming = True
        agent._persist_disabled = True
        if agent.tools:
            raise RuntimeError("Narration requires an empty toolset.")
        agent._cached_system_prompt = prompt
        agent._cached_system_prompt_static = prompt
        return agent
    except Exception:
        agent.close()
        raise


def prepare():
    """Load trusted prompts and constructor imports without inference or history."""
    runtime = Path(os.environ["HERMES_HOME"])
    runtime.mkdir(parents=True, exist_ok=True)
    logging.disable(logging.CRITICAL)
    sys.path.insert(0, os.environ["DND_HERMES_DIR"])
    from run_agent import AIAgent
    from agent import agent_init
    agent_init.MINIMUM_CONTEXT_LENGTH = 4096
    prompts = {task: load_prompt(task, runtime) for task in ('interpret', 'narrate')}
    # The first constructor loads provider/tool-registry code lazily. Do that
    # before readiness, then release its client; no conversation or history is
    # created and no agent state is retained across player turns.
    warm_agent = _new_agent(AIAgent, prompts['interpret'][0], interpreting=True)
    warm_agent.close()
    return AIAgent, prompts


def run_turn(payload, metadata, prepared, *, record_history=False):
    """Each turn gets a fresh agent; only imports and trusted prompts stay warm."""
    started_at, started = time.time(), time.monotonic()
    payload = dict(payload)
    interpreting = payload.pop("task", "narrate") == "interpret"
    agent_type, prompts = prepared
    prompt, loaded_skills = prompts['interpret' if interpreting else 'narrate']
    metadata = {**metadata, 'loaded_skills': loaded_skills}
    agent = None
    history = RequestHistory()
    raw_response, history_end = "", "worker_failed"
    message = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    result = {"error": "Hermes could not complete this narration."}
    timings = {}
    try:
        if record_history:
            history = RequestHistory.start(Path(os.environ["HERMES_HOME"]), metadata,
                                           os.environ["DND_MODEL_NAME"], message)
        agent = _new_agent(agent_type, prompt, interpreting=interpreting)
        model_started = time.monotonic()
        timings['setup_ms'] = round((model_started - started) * 1000, 1)
        response = agent.run_conversation(message, system_message=prompt)
        timings['model_ms'] = round((time.monotonic() - model_started) * 1000, 1)
        raw_response = guard_model_text(
            str(response.get("final_response") or ""), structured=interpreting,
            boundary="hermes_worker").text
        if response.get("completed") and not response.get("failed") and not response.get("interrupted") and response.get("final_response"):
            if interpreting:
                try:
                    result = {"decision": normalize_decision(json.loads(raw_response, object_pairs_hook=_decision_object))}
                except ValueError:
                    result = {"error": "Hermes returned malformed decision JSON.", "raw_response": raw_response[:2000]}
            else:
                result = {"text": raw_response}
            history_end = "response_received" if "error" not in result else "invalid_json"
        else:
            history_end = "response_failed"
            result = {"error": "Hermes did not complete the response.", "raw_response": raw_response[:2000]}
    except Exception as exc:
        result = {"error": "Hermes worker failed: " + type(exc).__name__}
    finally:
        cleanup_started = time.monotonic()
        if record_history:
            history.finish(raw_response, history_end)
        if agent is not None:
            agent.close()
        timings['cleanup_ms'] = round((time.monotonic() - cleanup_started) * 1000, 1)
    return result, {'metadata': metadata, 'input_text': message,
                    'output_text': raw_response[:2000], 'end_reason': history_end,
                    'started_at': started_at, 'finished_at': time.time()}, timings


def prefill_prompt(payload, prepared):
    """Send one bounded cache-preparation request, without an agent conversation.

    Hermes continues truncated answers automatically, so its conversation loop
    must not handle the intentionally incomplete one-token result. These are
    the same cached system instructions and serialized user context as a real
    interpretation; only the completion limit differs. The result is discarded.
    """
    payload = dict(payload)
    if payload.pop('task', None) != 'interpret':
        raise ValueError('Only interpretation prompts can be prepared')
    prompt = prepared[1]['interpret'][0]
    body = {
        'model': os.environ['DND_MODEL_NAME'],
        'messages': [{'role': 'system', 'content': prompt},
                     {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}],
        'max_tokens': 1, 'temperature': 0.0, 'stream': False,
        'chat_template_kwargs': {'enable_thinking': False},
        'response_format': {'type': 'json_schema', 'json_schema': {
            'name': 'dungeon_master_decision', 'strict': True, 'schema': DECISION_SCHEMA}},
    }
    request = Request(os.environ['DND_MODEL_URL'].rstrip('/') + '/chat/completions',
                      data=json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode(),
                      headers={'Content-Type': 'application/json',
                               'Authorization': 'Bearer ' + os.environ.get('DND_MODEL_API_KEY', 'local-no-key')})
    # urllib does not retry completion failures. The parent also bounds the
    # worker exchange, including imports, and can kill it during shutdown.
    with urlopen(request, timeout=15) as response:
        encoded = response.read(65537)
    if len(encoded) > 65536:
        raise ValueError('Prompt preparation response exceeded its size limit')
    result = json.loads(encoded)
    if not isinstance(result, dict) or not isinstance(result.get('choices'), list) or not result['choices']:
        raise ValueError('Prompt preparation response was invalid')
    return {'prefilled': True}


def main() -> None:
    # stdout contains only the protocol. Hermes prints stay private across imports,
    # initialization, conversation and close, including the persistent loop.
    serving = sys.argv[1:] == ['--serve']
    output = sys.stdout
    with open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        prepared = prepare()
        if not serving:
            payload = json.load(sys.stdin)
            try:
                metadata = json.loads(os.environ.get('DND_HERMES_HISTORY_META', '{}'))
            except ValueError:
                metadata = {}
            result, _, _ = run_turn(payload, metadata, prepared, record_history=True)
            print(json.dumps(result, ensure_ascii=False), file=output, flush=True)
            return
        history_writer = BackgroundHistory(db_path=Path(os.environ['HERMES_HOME']) / 'state.db')
        try:
            print('{"ready":1}', file=output, flush=True)
            while True:
                line = sys.stdin.buffer.readline(65537)
                if not line:
                    return
                if len(line) > 65536 or not line.endswith(b'\n'):
                    raise ValueError('Worker request exceeded its line limit')
                request = json.loads(line)
                if (not isinstance(request, dict) or not isinstance(request.get('id'), str)
                        or not 1 <= len(request['id']) <= 128):
                    raise ValueError('Invalid worker request identifier')
                if 'command' in request:
                    command = request['command']
                    if command == 'prefill' and set(request) == {'id', 'command', 'payload'}:
                        if not isinstance(request['payload'], dict) or request['payload'].get('task') != 'interpret':
                            raise ValueError('Invalid prompt preparation payload')
                        try:
                            result = prefill_prompt(request['payload'], prepared)
                        except Exception:
                            result = {'error': 'Hermes prompt preparation failed.'}
                        print(json.dumps({'id': request['id'], 'result': result, 'timings': {}}),
                              file=output, flush=True)
                        continue
                    if command == 'end_adventure' and set(request) == {'id', 'command', 'session_id', 'reason'}:
                        history_writer.end(request['session_id'], request['reason'])
                    elif command == 'record_interrupted' and set(request) == {'id', 'command', 'event'}:
                        history_writer.record(request['event'], model=os.environ['DND_MODEL_NAME'])
                    elif command == 'shutdown' and set(request) == {'id', 'command'}:
                        history_writer.close()
                    else:
                        raise ValueError('Invalid worker control')
                    print(json.dumps({'id': request['id'], 'result': {'ack': True}, 'timings': {}}),
                          file=output, flush=True)
                    if command == 'shutdown':
                        return
                    continue
                if (set(request) != {'id', 'payload', 'metadata'}
                        or not isinstance(request['payload'], dict) or not isinstance(request['metadata'], dict)
                        or request['metadata'].get('request_id') != request['id']
                        or request['payload'].get('task') not in ('interpret', 'narrate')):
                    raise ValueError('Invalid worker request')
                result, history, timings = run_turn(request['payload'], request['metadata'], prepared)
                history_writer.record(history, model=os.environ['DND_MODEL_NAME'])
                print(json.dumps({'id': request['id'], 'result': result, 'timings': timings}, ensure_ascii=False),
                      file=output, flush=True)
        finally:
            history_writer.close()


if __name__ == "__main__":
    main()
