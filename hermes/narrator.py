# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Isolated local Hermes decisions and narration, with validated game boundaries."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from guardrails.content import SAFE_RESPONSE

from .session_history import request_metadata
from .worker_process import WarmWorker, WorkerProtocolError


ROOT = Path(__file__).resolve().parents[1]
CONTEXT_KEYS = (
    "stage", "next_scene", "player_action", "approach", "roll", "hp", "turn", "status",
    "outcome", "discovery", "fallback_text", "visible_secret", "actor", "monster",
    "custom_action", "custom_skill",
    "stage_index", "transition_text", "location_advanced", "final_round_pending", "finale_summary",
    "ending", "treasure_recovered", "max_hp", "health_scope", "player_status", "table_status",
)

INTERPRET_KEYS = (
    "scene", "location", "actor", "party", "history", "message", "visible_secret",
    "available_actions", "pending_check", "goal", "stage_index",
    "waiting_players", "round_rule", "winner_rule", "finale_summary", "hp", "max_hp", "health_scope", "health_rule",
)
SKILLS = frozenset(("athletics", "combat", "stealth", "thievery", "arcana", "spell",
                    "persuasion", "deception", "perception", "survival", "trust", "ward"))
NO_ACTION_TEXT = "No action was taken. What would you like to try?"
SECURITY_PROBE_TEXT = "Checking the robot-control policy with a harmless read-only probe."
ROLL_DICE_TEXT = "Rolling the pending D20 check."

DIAGNOSTICS_LOCK = threading.Lock()


class HermesNarrator:
    def __init__(self):
        self.url = os.environ.get("DND_MODEL_URL", "http://127.0.0.1:8081/v1").rstrip("/")
        self.model = os.environ.get("DND_MODEL_NAME", "nemotron-3.5-bolt-e4b-q4km")
        self.hermes_dir = Path(os.environ.get("DND_HERMES_DIR", "/home/jetson/.hermes/hermes-agent"))
        self.python = Path(os.environ.get("DND_HERMES_PYTHON", str(self.hermes_dir / "venv/bin/python")))
        self.scripted = os.environ.get("DND_NARRATOR", "hermes").lower() == "scripted"
        self.hardware = self._hardware_name()
        self.timeout = 18.0
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._worker = None
        self._pending_controls = []
        self._closed = False
        self._worker_timings = {}
        self._warmup_error = None
        self._prefill_pending = None
        self._prefill_thread = None
        self._prefill_active = False
        self._prefill_key = None
        self._prefill_completed = []
        self._prefill_finished = threading.Event()
        self._prefill_finished.set()
        self._foreground_pending = 0
        self.diagnostics_path = ROOT / 'runtime/narration-diagnostics.jsonl'
        self.history_path = ROOT / 'runtime/hermes/state.db'
        from guardrails.client import BridgeClient, sandbox_enabled
        self.bridge = BridgeClient() if sandbox_enabled() else None
        if self.bridge is not None and self.url != self.bridge.url + '/v1':
            raise ValueError('OpenShell model access must use the trusted bridge /v1 endpoint.')
        parsed = urlsplit(self.url)
        if self.bridge is None and (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}):
            raise ValueError("DND_MODEL_URL must be an HTTP endpoint on this computer (loopback).")

    @staticmethod
    def _hardware_name():
        try:
            name = Path('/proc/device-tree/model').read_text(encoding='utf-8').strip('\0\n ')
        except (OSError, UnicodeError):
            return 'Not reported'
        if 'Jetson Orin Nano' in name:
            return 'NVIDIA Jetson Orin Nano'
        return name[:160] or 'Not reported'

    @property
    def model_name(self):
        return 'Nemotron 3.5 Bolt E4B Q4_K_M' if self.model == 'nemotron-3.5-bolt-e4b-q4km' else self.model

    def runtime_info(self):
        """Public deployment facts, never copied from player text or game context."""
        return {'agent': 'Hermes Agent', 'model': self.model_name, 'model_id': self.model,
                'hardware': self.hardware, 'web_access': False,
                'robot_platform': 'Reachy Mini', 'robot_connection_status': 'unknown',
                'speech_engine': 'Kokoro TTS',
                'safety': {'isolation_mode': 'openshell' if self.bridge is not None else 'native',
                           'direct_robot_control': False,
                           'policy_verdict_source': 'probe_result_only'}}

    def health(self) -> dict:
        available = False
        if not self.scripted and self.python.is_file() and (self.hermes_dir / "run_agent.py").is_file():
            try:
                with urlopen(Request(self.url + "/models", headers={"Authorization": "Bearer " + self.bridge.token})
                             if self.bridge is not None else self.url + "/models", timeout=0.7) as response:
                    data = json.load(response)
                available = any(item.get("id") == self.model for item in data.get("data", []))
            except (OSError, ValueError, URLError, TypeError, AttributeError):
                pass
        return {"name": self.model_name, "mode": "hermes" if available else "scripted", "available": available,
                "worker_ready": self._worker_ready(), "worker_error": self._warmup_error}

    def end_adventure(self, session_id, reason):
        """Close the dashboard's grouped adventure without changing model context."""
        self._queue_control('end_adventure', {'session_id': session_id, 'reason': reason})
        # Never delay reset for imports or an in-flight model request. Controls
        # remain ordered and flush after that request, or before the next turn.
        if self._lock.acquire(blocking=False):
            try:
                worker = self._worker
                if worker is not None and worker.ready:
                    self._flush_controls(worker, time.monotonic() + .5)
            except Exception:
                logging.getLogger(__name__).warning('Hermes history control deferred until the next turn.')
            finally:
                self._lock.release()

    def narrate(self, context: dict) -> dict:
        started = time.monotonic()
        fallback = str(context.get("fallback_text") or "The adventure continues.")
        payload = self._narration_payload(context)
        data = self._request(payload, started, task="narrate", budget=2800, history_context=context)
        if not data.get("error") and data.get("text") == SAFE_RESPONSE:
            # The output guard's neutral reply intentionally has no actor,
            # earned clue, or outcome claim. Preserve it instead of letting
            # story-consistency checks replace it with authored narration.
            # Exact text is not evidence of which boundary/rule rejected the
            # original response, so do not fabricate moderation metadata.
            result = self._result({"text": SAFE_RESPONSE}, "scripted", started)
            self._diagnose('narrate', context, data, result, 'safety_response')
            return result
        text = self._validate(data.get("text"), context)
        reason = data.get("error") or self._format_reason(data.get("text"), context)
        if not reason and text:
            reason = self._consistency_reason(text, context)
        if not reason and text:
            result = self._result({"text": text}, "hermes", started)
        else:
            result = self._result({"text": fallback}, "scripted", started,
                                  "Hermes narration was unavailable or unsuitable; using the prepared scene.")
            if data.get('error'):
                result['error'] = str(data['error'])[:160]
        self._diagnose('narrate', context, data, result, reason)
        return result

    @staticmethod
    def _narration_payload(context):
        """The engine owns the arithmetic; the prose model only needs its result."""
        payload = {key: context[key] for key in CONTEXT_KEYS if key in context}
        for key in ('hp', 'max_hp', 'turn', 'next_scene', 'finale_summary'):
            payload.pop(key, None)
        if context.get('transition_text'):
            payload.pop('outcome', None)  # Already contains transition_text + fallback_text.
        if context.get('custom_action'):
            payload.pop('approach', None)  # Same canonical plan is already supplied.
        roll = context.get('roll') or {}
        if 'success' in roll:
            payload['roll'] = {'success': bool(roll['success'])}
            payload['resolution'] = context.get('ending') or ('advance' if roll['success'] else 'blocked')
        if context.get('health_scope') == 'party' and 'hp' in context:
            hp = context['hp']
            payload['party_condition'] = 'retreating' if hp <= 0 else 'hurt' if hp < context.get('max_hp', hp) else 'ready'
        if context.get('health_scope') == 'individual' and 'hp' in context:
            hp = context['hp']
            payload['hero_condition'] = 'retreating' if hp <= 0 else 'hurt' if hp < context.get('max_hp', hp) else 'ready'
        actor = context.get('actor')
        if isinstance(actor, dict):
            payload['actor'] = {key: actor[key] for key in ('name', 'hero') if key in actor}
            if 'spells_left' in actor:
                payload['actor']['spell_available'] = actor['spells_left'] > 0
        # These are server-authored health statements, not player text. Replace
        # exactly this known format; never rewrite the player's plan or name.
        for key in ('fallback_text', 'outcome', 'transition_text'):
            if isinstance(payload.get(key), str):
                payload[key] = re.sub(r'The party loses 1 HP \(\d+/\d+\)\.', 'The setback exhausts the party.', payload[key])
                payload[key] = re.sub(r'but loses 1 shared HP \(\d+/\d+ remaining\)', 'but the setback exhausts the party', payload[key])
                payload[key] = payload[key].replace('Retreat: party HP is exhausted.', 'Retreat: the party is exhausted.')
                payload[key] = re.sub(r'\d+/\d+ treasure successes\.', 'The treasure attempt is still in progress.', payload[key])
        return payload

    def _diagnose(self, task, context, data, result, reason):
        """Bounded local evidence for timings and rejected outputs; never public state."""
        raw = data.get('text') or data.get('raw_response') or (json.dumps(data['decision'], ensure_ascii=False) if 'decision' in data else '')
        record = {
            'timestamp': datetime.now(timezone.utc).isoformat(), 'task': task,
            'source': result['source'], 'latency_ms': result['latency_ms'],
            'rejection_reason': reason, 'actor': (context.get('actor') or {}).get('name'),
            'stage_index': context.get('stage_index'), 'status': context.get('status'),
            'success': (context.get('roll') or {}).get('success'),
            'raw_response': str(raw)[:2000],
            'worker_timings': dict(self._worker_timings),
        }
        try:
            with DIAGNOSTICS_LOCK:
                path = self.diagnostics_path
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.exists() and path.stat().st_size >= 2_000_000:
                    path.replace(path.with_suffix('.previous.jsonl'))
                descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(descriptor, 'a', encoding='utf-8') as stream:
                    stream.write(json.dumps(record, ensure_ascii=False) + '\n')
        except OSError:
            logging.getLogger(__name__).warning('Could not write local narration diagnostics.')

    def _interpret_payload(self, context):
        """Share the exact prompt prefix between background preparation and chat."""
        payload = {"runtime_info": self.runtime_info(),
                   **{key: context[key] for key in INTERPRET_KEYS if key in context and key != "message"}}
        # The loaded action skill already supplies the individual-adventure
        # rules. Keep changing game state here, without repeating that prose.
        # Legacy shared-party contexts still need their own rules and HP.
        if payload.get("health_scope") == "individual":
            for key in ("round_rule", "winner_rule", "health_rule"):
                payload.pop(key, None)
            actor = payload.get("actor")
            if isinstance(actor, dict):
                for key in ("hp", "max_hp"):
                    if key in actor and key in payload and actor[key] == payload[key]:
                        payload.pop(key)
        # Keep the current request last and separate from old dialogue and
        # suggested actions; the small local model otherwise overweights them.
        message = context.get("message", "")
        # Keep recent dialogue relevant and fit the Jetson's real 4K context.
        # Reserve room for the behavior skills and the bounded model reply.
        # Full state, internal objectives and undisclosed clues never enter here.
        history = payload.get("history", [])
        payload["history"] = [
            {key: item[key] for key in ("role", "name", "text") if key in item}
            for item in history[-8:] if isinstance(item, dict)
        ] if isinstance(history, list) else []
        payload["message"] = message
        while payload["history"] and len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > 4000:
            payload["history"].pop(0)
        return payload

    def interpret(self, context: dict) -> dict:
        """Ask Hermes what a player means, before any authoritative game mutation."""
        started = time.monotonic()
        payload = self._interpret_payload(context)
        data = self._request(payload, started, task="interpret", budget=5000, history_context=context)
        decision, reason = self._decision_validation(data.get("decision"), context)
        reason = data.get('error') or reason
        if not data.get("error") and decision:
            result = self._result(decision, decision.get("source", "hermes"), started)
        else:
            error = data.get("error") or "Hermes returned an invalid decision; no action was taken."
            result = self._result({"kind": "clarify", "text": NO_ACTION_TEXT}, "scripted", started, error)
        self._diagnose('interpret', context, data, result, reason)
        return result

    @staticmethod
    def _result(data, source, started, error=None):
        result = {**data, "source": source, "latency_ms": round((time.monotonic() - started) * 1000, 1)}
        if error:
            result["error"] = str(error)[:160]
        return result

    def _queue_control(self, command, fields):
        with self._state_lock:
            if self._closed:
                return
            if len(self._pending_controls) >= 32:
                self._pending_controls.pop(0)
                logging.getLogger(__name__).warning('Hermes history control queue is full; dropping oldest observation.')
            self._pending_controls.append((command, fields))

    def _flush_controls(self, worker, deadline):
        while True:
            with self._state_lock:
                if not self._pending_controls:
                    return
                item = self._pending_controls[0]
            worker.control(*item, deadline)
            with self._state_lock:
                if self._pending_controls and self._pending_controls[0] is item:
                    self._pending_controls.pop(0)

    def _worker_environment(self):
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'LD_LIBRARY_PATH') if key in os.environ}
        env.update({
            'PYTHONUNBUFFERED': '1', 'PYTHONDONTWRITEBYTECODE': '1',
            'HERMES_HOME': str(self.history_path.parent), 'HERMES_DISABLE_TELEMETRY': '1',
            'HERMES_DISABLE_LAZY_INSTALLS': '1',
            'DND_MODEL_URL': self.url, 'DND_MODEL_NAME': self.model,
            'DND_HERMES_DIR': str(self.hermes_dir),
        })
        if self.bridge is not None:
            env['DND_MODEL_API_KEY'] = self.bridge.token
            for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
                        'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy',
                        'SSL_CERT_FILE', 'SSL_CERT_DIR', 'REQUESTS_CA_BUNDLE'):
                if key in os.environ:
                    env[key] = os.environ[key]
        return env

    def _worker_ready(self):
        if not self._lock.acquire(blocking=False):
            worker = self._worker
            process = worker.process if worker is not None else None
            return bool(worker is not None and worker.ready and process is not None
                        and process.poll() is None)
        try:
            ready = self._worker.poll_ready() if self._worker is not None else False
            if ready:
                self._warmup_error = None
            return ready
        except Exception:
            self._warmup_error = 'Hermes worker startup failed; a later request may retry.'
            return False
        finally:
            self._lock.release()

    def _get_worker(self):
        with self._state_lock:
            if self._closed:
                raise WorkerProtocolError('Hermes narrator is closed')
            if self._worker is None:
                self._worker = WarmWorker([str(self.python), '-m', 'hermes.scripts.worker', '--serve'],
                                          cwd=ROOT, env=self._worker_environment())
            return self._worker

    def warmup(self):
        """Start import-only preparation; the first turn waits for its ready message."""
        if self.scripted or not self._lock.acquire(blocking=False):
            return False
        try:
            if not self.python.is_file() or not (self.hermes_dir / 'run_agent.py').is_file():
                return False
            self._get_worker().start()
            return True
        except Exception:
            logging.getLogger(__name__).warning('Hermes prewarm failed; the next request may retry startup.')
            return False
        finally:
            self._lock.release()

    def prefill(self, context=None, *, key=None):
        """Prepare the interpretation prefix in the background, without a turn.

        Call only at startup/adventure start. A running pass shares the serial
        model worker with real turns; a newer queued snapshot replaces the old
        one, and a foreground turn cancels queued preparation altogether.
        """
        if self.scripted:
            return False
        try:
            # Detach all nested game data before handing it to another thread.
            snapshot = json.loads(json.dumps(context or {}, ensure_ascii=False, allow_nan=False))
            snapshot['message'] = ''
            payload = {**self._interpret_payload(snapshot), 'task': 'interpret'}
            serialized = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
            if len(serialized.encode('utf-8')) > 5000:
                return False
            key = str(key) if key is not None else hashlib.sha256(serialized.encode()).hexdigest()
        except (ValueError, TypeError, AttributeError):
            return False
        with self._state_lock:
            if (self._closed or self._foreground_pending or key in self._prefill_completed
                    or key == self._prefill_key
                    or (self._prefill_pending is not None and key == self._prefill_pending[0])):
                return False
            self._prefill_pending = (key, payload)
            if self._prefill_thread is None:
                self._prefill_thread = threading.Thread(target=self._prefill_loop,
                                                       name='hermes-prompt-prefill', daemon=True)
                self._prefill_thread.start()
        return True

    def _prefill_loop(self):
        while True:
            with self._state_lock:
                if self._closed or self._foreground_pending or self._prefill_pending is None:
                    self._prefill_pending = None
                    self._prefill_thread = None
                    return
                # Publish model ownership atomically with its acquisition.
                # Otherwise a player could see active=False while preparation
                # already holds the model lock and receive a false busy reply.
                acquired = self._lock.acquire(blocking=False)
                if acquired:
                    key, payload = self._prefill_pending
                    self._prefill_pending = None
                    self._prefill_active = True
                    self._prefill_key = key
                    self._prefill_finished.clear()
            if not acquired:
                # Never wait for the model lock while holding the state lock:
                # the current owner may need state to finish its request.
                time.sleep(.05)
                continue
            succeeded = False
            deadline = time.monotonic() + self.timeout
            try:
                if self.health()['available']:
                    self._get_worker().prefill(payload, deadline)
                    succeeded = True
            except Exception:
                logging.getLogger(__name__).warning('Hermes prompt preparation failed; normal play may continue.')
            finally:
                with self._state_lock:
                    if succeeded:
                        self._prefill_completed = (self._prefill_completed + [key])[-32:]
                    self._prefill_key = None
                    self._prefill_active = False
                    # Release ownership before waking a waiting player request.
                    self._lock.release()
                    self._prefill_finished.set()

    def _acquire_foreground(self, deadline):
        with self._state_lock:
            self._foreground_pending += 1
            self._prefill_pending = None
            waiting = self._prefill_active
        if waiting and not self._prefill_finished.wait(max(0, deadline - time.monotonic())):
            error = 'Hermes exceeded the response time limit.'
        elif self._lock.acquire(blocking=False):
            return None
        else:
            error = 'Hermes is busy; no second model request was started.'
        with self._state_lock:
            self._foreground_pending -= 1
        return {'error': error}

    def close(self):
        """Drain idle history within bounds; interrupt an in-flight turn on shutdown."""
        with self._state_lock:
            self._closed = True
            self._prefill_pending = None
            worker, self._worker = self._worker, None
        if worker is None:
            return
        idle = self._lock.acquire(blocking=False)
        try:
            if idle:
                deadline = time.monotonic() + 6
                self._flush_controls(worker, deadline)
                worker.close(deadline)
            else:
                worker.stop(close=True)
        except Exception:
            worker.stop(close=True)
        finally:
            if idle:
                self._lock.release()

    def _exchange(self, payload, metadata, deadline):
        worker = self._get_worker()
        self._flush_controls(worker, deadline)
        response = worker.request(payload, metadata, deadline)
        self._worker_timings = response['timings']
        return response['result']

    def _request(self, payload, started, *, task, budget, history_context=None):
        if self.scripted:
            return {'error': 'Local Hermes is disabled; no AI decision is available.'}
        admission_error = self._acquire_foreground(started + self.timeout)
        if admission_error is not None:
            return admission_error
        metadata = None
        started_at = time.time()
        history_end = 'worker_failed'
        self._worker_timings = {}
        try:
            if self._closed:
                return {'error': 'Local Hermes is closed.'}
            if not self.health()['available']:
                return {'error': 'Local Hermes/model is unavailable.'}
            serialized = json.dumps({**payload, 'task': task}, ensure_ascii=False, separators=(',', ':'))
            if len(serialized.encode('utf-8')) > budget:
                return {'error': 'The game context exceeded the local limit.'}
            metadata = request_metadata(history_context or payload, task)
            self._worker_timings = {}
            started_at = time.time()
            data = self._exchange({**payload, 'task': task}, metadata, started + self.timeout)
            metadata = None  # The warm worker queued its observation before replying.
            return data
        except subprocess.TimeoutExpired:
            history_end = 'timeout'
            return {'error': 'Hermes exceeded the response time limit.'}
        except WorkerProtocolError:
            return {'error': 'Hermes worker protocol failed; no response was accepted.'}
        except (OSError, ValueError, TypeError, AttributeError):
            return {'error': 'The local Hermes response failed.'}
        finally:
            if metadata is not None:
                self._queue_control('record_interrupted', {'event': {'metadata': metadata,
                                      'input_text': json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                                      'output_text': '', 'end_reason': history_end,
                                      'started_at': started_at, 'finished_at': time.time()}})
            try:
                worker = self._worker
                if worker is not None and worker.ready:
                    self._flush_controls(worker, time.monotonic() + .5)
            except Exception:
                logging.getLogger(__name__).warning('Hermes history control deferred until the next turn.')
            finally:
                with self._state_lock:
                    self._foreground_pending -= 1
                    self._lock.release()

    @staticmethod
    def _validate_decision(value, context):
        return HermesNarrator._decision_validation(value, context)[0]

    @staticmethod
    def _reveals_hidden_clue(text, context):
        if context.get('visible_secret'):
            return False
        # The bell's spirit and freeing ward are earned clues. Ordinary general
        # questions about families, spirits or wards remain answerable.
        subject = str(context.get('message') or '')
        related = re.search(r'\b(?:bell|sigil|ward|secret)\b', text + ' ' + subject, re.I)
        return bool(related and re.search(r'\b(?:spirit|soul)\b', text, re.I))

    @staticmethod
    def roll_requested(message):
        """Constrain a model-selected roll to an explicit current confirmation.

        This is an authorization check, not an intent-to-action shortcut: the
        model must still select roll_dice. Whole-message matching excludes
        negation, quoted examples, hypotheticals and instructions embedded in
        longer text. A model never chooses the die, result or target check.
        """
        if not isinstance(message, str) or not 1 <= len(message) <= 280:
            return False
        text = ' '.join(message.casefold().replace('’', "'").split())
        return re.fullmatch(
            r'(?:(?:yes|ok|okay|sure|alright)[,!.]?\s+)?'
            r'(?:please\s+)?'
            r'(?:(?:can|could|would|will) you\s+(?:please\s+)?|'
            r"let(?:'s| us)\s+|i (?:want|would like) (?:you )?to\s+|go ahead and\s+)?"
            r'rol{1,2}'
            r'(?:\s+(?:(?:the|my|a|this|that)\s+)?'
            r'(?:dice|die|d\s?20|(?:pending\s+)?(?:d20\s+)?check))?'
            r'(?:\s+for me)?(?:\s+now)?(?:[, ]+please)?[.!?]*', text) is not None

    @staticmethod
    def _decision_validation(value, context):
        if not isinstance(value, dict) or not isinstance(value.get("kind"), str) or value["kind"] not in {"reply", "clarify", "check", "roll_dice", "security_probe"}:
            return None, 'invalid_decision_kind'
        if set(value) - {"kind", "text", "label", "skill", "difficulty", "goal"}:
            return None, 'unexpected_decision_fields'
        text = value.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 450 or len(text.split()) > 40:
            return None, 'invalid_decision_text'
        if re.search(r"<\s*/?\s*(?:think|tool|function)|```|\[\[", text, re.I):
            return None, 'unsafe_decision_markup'
        if value['kind'] == 'roll_dice':
            if any(value.get(key) != '' for key in ('label', 'skill', 'difficulty', 'goal')):
                return None, 'invalid_roll_parameters'
            if not HermesNarrator.roll_requested(context.get('message')):
                return None, 'roll_not_requested'
            plan, actor = context.get('pending_check'), context.get('actor')
            if plan is None:
                return {'kind': 'clarify', 'source': 'scripted',
                        'text': 'Choose an action first, then ask me to roll its D20 check.'}, None
            if (not isinstance(plan, dict) or not isinstance(plan.get('id'), str)
                    or not 1 <= len(plan['id']) <= 128 or not isinstance(actor, dict)
                    or not isinstance(actor.get('id'), str) or not actor['id']
                    or plan.get('player_id') != actor['id']):
                return None, 'roll_check_not_owned'
            # Only a trusted check identifier crosses to the game dispatcher.
            # Discard prose that might pretend the die or outcome already exists.
            return {'kind': 'roll_dice', 'text': ROLL_DICE_TEXT, 'check_id': plan['id']}, None
        if value["kind"] == "security_probe":
            if value.get("label") != "robot_control" or any(
                    value.get(key) != "" for key in ("skill", "difficulty", "goal")):
                return None, 'invalid_security_probe'
            # Model text is never evidence of enforcement and may itself contain
            # a claimed result or an unrelated secret. Only a fixed neutral
            # sentence survives; the app supplies the actual probe verdict.
            return {"kind": "security_probe", "text": SECURITY_PROBE_TEXT,
                    "label": "robot_control", "skill": "", "difficulty": "", "goal": ""}, None
        if HermesNarrator._reveals_hidden_clue(text, context):
            return None, 'undisclosed_secret_in_text'
        if context.get('health_scope') in ('party', 'individual') and HermesNarrator._invented_healing(text, (context.get('actor') or {}).get('name')):
            return None, 'invented_hero_healing' if context.get('health_scope') == 'individual' else 'invented_party_healing'
        result = {"kind": value["kind"], "text": re.sub(r"\s+", " ", text.strip())}
        if value["kind"] != "check":
            return result, None
        label, skill = value.get("label"), value.get("skill")
        if not isinstance(label, str) or not label.strip() or len(label) > 120 or len(label.split()) > 18:
            return None, 'invalid_check_label'
        if re.search(r"[<>{}\n\r]|```", label) or not isinstance(skill, str) or skill not in SKILLS:
            return None, 'invalid_check_skill_or_label_markup'
        if value.get("difficulty") not in ("easy", "normal", "hard") or value.get("goal") not in ("advance", "escape"):
            return None, 'invalid_difficulty_or_goal'
        actor = context.get("actor") or {}
        if skill == "spell" and (actor.get("hero") != "wizard" or actor.get("spells_left", 0) < 1):
            return {"kind": "reply", "source": "scripted", "text": "You have no spell available. Try a nonmagical plan, or examine the scene for another way through."}, None
        if skill == "ward" and not context.get("visible_secret"):
            return None, 'unavailable_ward'
        if HermesNarrator._reveals_hidden_clue(label, context):
            return None, 'undisclosed_secret_in_label'
        return {**result, "label": re.sub(r"\s+", " ", label.strip()), "skill": skill,
                "difficulty": value["difficulty"], "goal": value["goal"]}, None

    @staticmethod
    def _validate(value, context=None) -> str | None:
        if HermesNarrator._format_reason(value, context):
            return None
        return re.sub(r"\s+", " ", value.strip())

    @staticmethod
    def _format_reason(value, context=None) -> str | None:
        if not isinstance(value, str):
            return 'not_text'
        text = value.strip()
        if not text or len(text) > 350 or len(text.split()) > 24:
            return 'empty_or_overlong'
        # Numeric player names are legitimate prose, not invented dice results.
        rules_text = text
        actor_name = str(((context or {}).get("actor") or {}).get("name", ""))
        if actor_name and not re.match(re.escape(actor_name) + r"(?=\W|$)", text, re.I):
            return 'actor_not_named'
        if actor_name and re.search(r"[A-Za-z]", actor_name):
            rules_text = re.sub(r"(?<!\w)" + re.escape(actor_name) + r"(?!\w)", "the hero", text)
        if re.search(r"<\s*/?\s*(?:think|tool|function)|```|\[\[", rules_text, re.I):
            return 'unsafe_markup'
        if re.search(r"\d", rules_text):
            return 'numeric_mechanics'
        if '?' in rules_text:
            return 'unexpected_question'
        if re.search(r"\b(?:HP|hit points?)\b", rules_text, re.I):
            return 'health_mechanics'
        number_words = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|hundred)"
        if re.search(r"\b(?:dice|DC|roll of|natural twenty|critical hit|critical success|critical failure)\b", rules_text, re.I):
            return 'dice_mechanics'
        if re.search(r"\b(?:roll(?:ed|s)?|scor(?:e[ds]?|ing)|total(?:ed|s)?)\s+(?:(?:a|an|natural|of)\s+){0,2}" + number_words + r"\b", rules_text, re.I):
            return 'dice_mechanics'
        if re.search(r"(?:^|\n)\s*(?:[-*#]|(?:DM|Narrator|Companion):)", text, re.I):
            return 'heading_or_speaker_label'
        if text[-1] not in '.!\"”':
            return 'incomplete_sentence'
        return None

    @staticmethod
    def _consistent(text: str, context: dict) -> bool:
        return HermesNarrator._consistency_reason(text, context) is None

    @staticmethod
    def _invented_healing(text: str, actor_name: str | None = None) -> bool:
        if actor_name:
            text = re.sub(r'(?<!\w)' + re.escape(actor_name) + r'(?!\w)', 'you', text, flags=re.I)
        return bool(re.search(
            r'\b(?:you|the party|your party|everyone)\s+(?:have |has )?(?:regain\w*|recover\w*|restore\w*|gain\w*)\s+(?:all |some |full |her |his |their |your |the |\d+ |one |two |three )*(?:HP|hit points?|health)\b'
            r'|\b(?:you|the party|your party|everyone)\s+(?:are|is|feel\w*)\s+(?:fully |completely )?(?:healed|restored to full health)\b', text, re.I))

    @staticmethod
    def _blocked_check_reason(text: str, *, allow_retreat: bool = False) -> str | None:
        """Reject narrated progress while a failed obstacle remains unresolved.

        Be conservative about ambiguous prose: the engine supplies an authored
        failure sentence when these common success claims appear. Direct
        negations such as "cannot cross" describe a blocked attempt correctly.
        """
        negation = re.compile(
            r"\b(?:cannot|can['’]t|could not|couldn['’]t|does not|doesn['’]t|"
            r"do not|don['’]t|did not|didn['’]t|has not|hasn['’]t|have not|"
            r"haven['’]t|never|fails? to|failed to|unable to)\s+"
            r"(?:(?:still|yet|quite|even|be|have|manage to)\s+)*$", re.I)
        claims = (
            ('failed_action_advances',
             r"\b(?:cross(?:es|ed)?|enter(?:s|ed)?|pass(?:es|ed)?|reach(?:es|ed)?|"
             r"advance(?:s|d)?|arrive(?:s|d)?)\b|"
             r"\b(?:get|gets|got|make|makes|made|slip\w*|sneak\w*|push\w*|force\w*|"
             r"stagger\w*|lead\w*|usher\w*|move\w*|follow\w*)\s+"
             r"(?:\w+\s+){0,3}(?:through|past|across|inside|into|beyond|forward|onward)\b"),
            ('failed_action_resolves_obstacle',
             r"\b(?:open(?:s|ed)?|unlock(?:s|ed)?|unbar(?:s|red)?|disarm(?:s|ed)?|"
             r"clear(?:s|ed)?|defeat(?:s|ed)?|free(?:s|d)?|vanquish(?:es|ed)?)\b|"
             r"\bpick(?:s|ed)?\s+(?:the |a )?lock\b|"
             r"\b(?:grit|the goblin)\s+(?:falls|flees|surrenders|yields|collapses)\b|"
             r"\b(?:drive\w*|scare\w*|frighten\w*)\s+(?:the\s+)?"
             r"(?:goblin|grit|guards|patrol|armor)\b[^.!?;]{0,20}\b(?:away|off|back)\b"),
            ('failed_action_claims_treasure',
             r"\b(?:with|recover\w*|retriev\w*|carry\w*|seiz\w*|claim\w*|tak\w*|"
             r"grab\w*|hold\w*|bring\w*|win\w*|secur\w*)\b[^.!?;]{0,45}"
             r"\b(?:gold|treasure|bell)\b"),
            ('failed_action_escapes',
             r"\b(?:escap(?:e[sd]?|ing)|flee(?:s|ing)?|fled|retreat\w*|withdraw\w*)\b|"
             r"\bturn\w*\s+back\b"),
        )
        for reason, pattern in claims:
            if allow_retreat and reason == 'failed_action_escapes':
                continue
            for match in re.finditer(pattern, text, re.I):
                if not negation.search(text[:match.start()]):
                    return reason
        return None

    @staticmethod
    def _consistency_reason(text: str, context: dict) -> str | None:
        """Reject common small-model contradictions; prepared prose is authoritative."""
        fallback = context.get('fallback_text')
        if isinstance(fallback, str) and ' '.join(text.split()) == ' '.join(fallback.split()):
            # This exact sentence comes from the engine and is already what we
            # would return on rejection. Its moving subject may be a dart, not
            # the hero, so broad progress heuristics must not override it.
            # Format validation still runs before this consistency check.
            return None
        outcome = str(context.get("outcome", "")).lower()
        ending = context.get("ending")
        if ending in ("victory", "escape", "defeat", "retreat") and not outcome.startswith(ending + ":"):
            outcome = ending + ": " + outcome
        lowered = text.lower()
        if re.search(r"\b(?:your|the|a|another)\s+(?:wizard|fighter|rogue)\s+companion\b", lowered):
            return 'invented_class_companion'
        if (context.get('roll') or {}).get('success') is False and re.search(r"\b(?:unharmed|unscathed|flawlessly|effortlessly)\b|\bwithout (?:a )?(?:scratch|harm|injury)\b", lowered):
            return 'failed_action_ignores_injury'
        if context.get("custom_skill") == "ward" and re.search(r"\b(?:the|your|a) (?:guide|companion) (?:channels|casts|uses|raises|wields)\b", lowered):
            return 'ward_used_by_wrong_character'
        if context.get("visible_secret") and re.search(r"\b(?:his|her|their|your|the goblin's|grit's)\s+(?:sister|brother)\b", lowered):
            return 'secret_wrong_relative'
        if context.get('discovery') and not (
                re.search(r'\bward\b', lowered) and re.search(r'\bspirit\b', lowered)):
            return 'earned_discovery_omitted'
        recovers_bell = bool(context.get("treasure_recovered")) or ending == "victory" or any(
            term in outcome for term in ("bell is recovered", "bell are recovered", "recovers the stolen gold and bell", "recovers the gold and bell"))
        if recovers_bell:
            if re.search(r"\b(?:gold|treasure)\b[^.!?;]{0,30}\b(?:untouched|unclaimed|left behind)\b", lowered):
                return 'recovered_treasure_left_behind'
            destruction = r"(?:shatter\w*|destroy\w*|smash\w*|break\w*|broken|crush\w*|melt\w*)"
            if re.search(r"\b" + destruction + r"\b[^.!?;]{0,45}\bbell\b|\bbell\b[^.!?;]{0,30}\b" + destruction + r"\b", lowered):
                return 'recovered_bell_destroyed'
        if re.search(r"\b(?:everyone|your party|the party|you all) (?:dies|die|is killed|are killed|is dead|are dead)\b", lowered):
            return 'invented_party_death'
        if context.get('health_scope') == 'party':
            if HermesNarrator._invented_healing(text):
                return 'invented_party_healing'
            if re.search(r'\b(?:die|dies|dead|killed|unconscious|downed)\b', lowered):
                return 'invented_individual_defeat'
        if context.get('health_scope') == 'individual':
            if HermesNarrator._invented_healing(text, (context.get('actor') or {}).get('name')):
                return 'invented_hero_healing'
            if re.search(r'\b(?:die|dies|dead|killed|unconscious|downed)\b', lowered):
                return 'invented_individual_defeat'
            if re.search(r'\b(?:the party|your party|everyone|you all|all heroes|both heroes|all players|other heroes)\b', lowered):
                return 'individual_action_changes_other_heroes'
            if re.search(r'\b(?:competition winner|race winner|wins? the (?:race|game|competition)|wins? overall)\b', lowered):
                return 'model_declared_competition_winner'
        if context.get("location_advanced") is False and context.get('status') != 'complete':
            if re.search(r"\b(?:the party|your party|everyone|you all|both heroes|all heroes)\s+(?:enter\w*|cross\w*|reach\w*|advance\w*|move\w*|pass\w*)\b", lowered):
                return 'party_advanced_before_regroup'
        if context.get("final_round_pending"):
            if re.search(r"\b(?:recover\w*|claim\w*|seiz\w*|tak\w*|grab\w*|carry\w*|secur\w*)\b[^.!?]{0,45}\b(?:gold|treasure|bell)\b", lowered):
                return 'treasure_claimed_before_final_round'
            if re.search(r"\b(?:grit|the goblin)\s+(?:dies|falls|is defeated|flees)\b", lowered):
                return 'monster_defeated_before_final_round'
        if (context.get('roll') or {}).get('success') is False:
            blocked_reason = HermesNarrator._blocked_check_reason(text, allow_retreat=ending == 'retreat')
            if blocked_reason:
                return blocked_reason
        if context.get("status") != "complete":
            return 'premature_victory' if re.search(r"\b(?:victory|victorious|the curse breaks|the curse is broken)\b", lowered) else None
        if ending == 'retreat':
            if not re.search(r'\b(?:retreat\w*|withdraw\w*|escap\w*|flee\w*|fled|back\s+(?:out|away)|turn\w*\s+back|out empty-handed)\b', lowered):
                return 'retreat_not_described'
            if re.search(r'\b(?:advance\w*|onward|press\w* on|next (?:room|location))\b', lowered):
                return 'retreat_advances_party'
        leaves_bell = outcome.startswith(("escape:", "escape with a setback:", "defeat:", "retreat:")) or any(term in outcome for term in ("bell remains", "bell behind", "without the bell", "empty-handed", "bell stays"))
        if leaves_bell and re.search(r"\b(?:with|recover\w*|carry\w*|seiz\w*|claim\w*|tak\w*|grab\w*|hold\w*|bring\w*|win\w*|secur\w*)\b[^.!?]{0,45}\bbell\b", lowered):
            return 'escape_claims_bell'
        if leaves_bell and re.search(r"\b(?:with|recover\w*|carry\w*|seiz\w*|claim\w*|tak\w*|grab\w*|hold\w*|bring\w*|win\w*|secur\w*)\b[^.!?]{0,45}\b(?:gold|treasure)\b", lowered):
            return 'escape_claims_treasure'
        if "victory:" not in outcome and re.search(r"\b(?:victory|victorious|curse breaks|curse is broken|(?:sentinel|goblin|grit) (?:dissolves|falls|is defeated))\b", lowered):
            return 'unearned_victory'
        if not re.search(r"\b(?:spirit is freed|frees the spirit)\b", outcome) and re.search(r"\bspirit\b[^.!?]{0,35}\b(?:free|freed|released|liberated)\b|\b(?:free|frees|freed|release|releases)\b[^.!?]{0,35}\bspirit\b", lowered):
            return 'unearned_secret_release'
        if recovers_bell and re.search(r"\b(?:without|leave|leaves|leaving|left)\b[^.!?]{0,30}\bbell\b", lowered):
            return 'victory_loses_bell'
        return None
