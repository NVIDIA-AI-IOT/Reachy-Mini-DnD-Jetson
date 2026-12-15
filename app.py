#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""One shared interface for independent heroes and a single local Hermes narrator."""
from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from speech import audio
from engine import Encounter, GameError, validate_text
from hermes import HermesNarrator
from guardrails.client import sandbox_enabled
from guardrails.content import guard_text
from guardrails.output import evidence, moderate_decision
from guardrails.probe import run_security_probe
from guardrails.observer import read_snapshot
from hermes.dashboard import HermesDashboard
from hermes.native_dashboard import NativeHermesDashboard, configured_port, game_csp

ROOT = Path(__file__).resolve().parent
REQUEST_TIMEOUT_SECONDS = 5.0
MAX_REQUEST_BYTES = 4096
ADVENTURE_WELCOME = (
    "I'm the Dungeon Master, your host for this Dungeons and Dragons adventure, "
    'powered by Hermes Agent on Jetson Orin Nano.'
)


class Table:
    def __init__(self, narrator=None, speech=None, speech_error=None):
        self.lock = threading.RLock()
        self.inference_lock = threading.Lock()
        self._policy_probe_lock = threading.Lock()
        self._policy_probe_at = float("-inf")
        self.game = Encounter()
        self.narrator = narrator or HermesNarrator()
        self.speech = speech
        self.speech_error = speech_error
        self._opening_spoken = False
        self._results_spoken = False
        self._cancel_speech()

    def warmup(self):
        """Prepare the shared game prompt while players choose their heroes."""
        prefill = getattr(self.narrator, 'prefill', None)
        if not callable(prefill):
            return
        try:
            with self.lock:
                context = self.game.prefill_context()
                phase = 'active' if context is not None else 'setup'
                prefill(context, key=f'{self.game.session_id}:{phase}')
        except Exception:
            # Preparation is optional; an actual question still runs normally.
            logging.getLogger(__name__).warning('Background game preparation was unavailable.')

    def _say(self, text, *, cue='speaking'):
        if self.speech is not None:
            try:
                if cue == 'speaking':
                    self.speech.say(self.game.session_id, text)
                else:
                    self.speech.say(self.game.session_id, text, cue=cue)
            except Exception:
                logging.exception('Reachy speech could not be queued')

    def _say_opening(self):
        if self._opening_spoken:
            return
        self._opening_spoken = True
        welcome = {'role': 'dm', 'text': ADVENTURE_WELCOME}
        self._guard_dm_messages([welcome])
        self._say(welcome['text'], cue='welcome')
        self._say_dm_messages(self.game.messages)

    @staticmethod
    def _guard_dm_messages(messages):
        for message in messages:
            if message.get('role') != 'dm':
                continue
            checked = guard_text(message.get('text'), boundary='game_delivery')
            if checked.blocked:
                message.update(text=checked.text, source='scripted', content_guard=evidence(checked))

    def _say_dm_messages(self, messages):
        self._guard_dm_messages(messages)
        # Keep scene changes and the next question together, but celebrate only
        # when the final standings are announced after the last hero's narration.
        text = '\n\n'.join(message['text'] for message in messages
                            if message.get('role') == 'dm'
                            and message.get('kind') not in ('security_probe', 'results'))
        if text:
            self._say(text)
        results = [message for message in messages
                   if message.get('role') == 'dm' and message.get('kind') == 'results']
        if results and not self._results_spoken:
            final = self.game.public()
            if final['results_final']:
                self._results_spoken = True
                self._say('\n\n'.join(message['text'] for message in results),
                          cue='victory' if final['winner_ids'] else 'speaking')
        # Capture this whole spoken turn before expiring old chat entries.
        self.game.trim_history()

    def _cancel_speech(self):
        if self.speech is not None:
            try:
                self.speech.cancel(self.game.session_id)
            except Exception:
                logging.exception('Reachy speech could not be cancelled')

    def _end_adventure_history(self, target, reason):
        """History is observational: a storage failure must not interrupt play."""
        end = getattr(self.narrator, 'end_adventure', None)
        if callable(end):
            try:
                end(target.session_id, reason)
            except Exception:
                logging.exception('Hermes adventure history could not be closed')

    def policy_probe(self, body):
        """One fixed observer check; never interpret text or change the adventure."""
        if body != {}:
            raise GameError('This check accepts no target or command.')
        if not self._policy_probe_lock.acquire(blocking=False):
            raise GameError('A policy check is already running.', 429)
        try:
            now = time.monotonic()
            if now - self._policy_probe_at < 10:
                raise GameError('Wait a few seconds before running another policy check.', 429)
            self._policy_probe_at = now
            return {'probe': run_security_probe('robot_control')}
        finally:
            self._policy_probe_lock.release()

    def speech_health(self):
        if self.speech is None:
            return {'enabled': bool(self.speech_error), 'available': False, 'error': self.speech_error}
        health = getattr(self.speech, 'health', None)
        if not callable(health):
            return {'enabled': True, 'available': True, 'error': None}
        try:
            return {**health(), 'enabled': True}
        except Exception:
            logging.exception('Reachy speech health could not be checked')
            return {'enabled': True, 'available': False,
                    'error': 'Reachy speech is unavailable. Restart the chat service to reconnect it.'}

    def state(self):
        with self.lock:
            self._guard_dm_messages(self.game.messages)
            result = self.game.public()
            # Only adapter evidence can describe a denial; configuration alone cannot.
            latest = next((message['security'].copy() for message in reversed(self.game.messages)
                           if 'security' in message), None)
            result['security'] = {'mode': 'openshell' if sandbox_enabled() else 'native',
                                  'latest': latest}
        result['model'] = self.narrator.health()
        result['speech'] = self.speech_health()
        return result

    def new(self, body):
        if not isinstance(body, dict):
            raise GameError('Send an adventure object.')
        start_intro = body.get("start_intro", False)
        if type(start_intro) is not bool:
            raise GameError("Choose whether to start the opening narration.")
        names = body.get('names')
        if isinstance(names, list):
            for name in names:
                if isinstance(name, str) and name.strip() and guard_text(name, boundary='hero_name').blocked:
                    raise GameError('Choose a respectful player name.')
        replacement = Encounter(body.get('players', 1), names, body.get('heroes'))
        with self.lock:
            # Browser resets are conditional, just like rolls and hero choices.
            # Legacy integrations can still create a table without a prior snapshot.
            if 'session_id' in body or 'revision' in body:
                self.game._validate_revision(body)
            previous = self.game
            self.game = replacement
            self._end_adventure_history(previous, 'reset')
            self._cancel_speech()
            self._opening_spoken = False
            self._results_spoken = False
            self.warmup()
            if start_intro or self.game.status == 'active':
                self._say_opening()
        return self.state()

    def hero(self, body):
        with self.lock:
            was_setup = self.game.status == 'setup'
            self.game.select_hero(body)
            if was_setup and self.game.status == 'active' and not self._opening_spoken:
                self.warmup()
                self._say_opening()
        return self.state()

    def lead(self, body):
        with self.lock:
            first_new_message = len(self.game.messages)
            self.game.select_lead(body)
            self._say_dm_messages(self.game.messages[first_new_message:])
        return self.state()

    def suggestion(self, body):
        with self.lock:
            first_new_message = len(self.game.messages)
            self.game.offer_suggestion(body)
            self._say_dm_messages(self.game.messages[first_new_message:])
        return self.state()

    def message(self, body):
        with self.lock:
            target = self.game
            previous_check = copy.deepcopy(target.pending_check)
            context = target.begin_message(body)
            context.update(session_id=target.session_id, revision=target.revision)
        acquired = self.inference_lock.acquire(blocking=False)
        try:
            if acquired:
                try:
                    decision = self.narrator.interpret(context)
                except Exception:
                    logging.exception('Dungeon Master interpretation failed')
                    decision = {'kind': 'clarify', 'source': 'scripted',
                                'text': 'I could not reply. Nothing was rolled or spent. Please try again.',
                                'error': 'Hermes interpretation was unavailable.'}
            else:
                decision = {'kind': 'clarify', 'source': 'scripted',
                            'text': 'One moment—I’m finishing a reply. Nothing was rolled or spent.',
                            'error': 'The local model was busy.'}
        finally:
            if acquired:
                self.inference_lock.release()
        decision = moderate_decision(decision)
        if isinstance(decision, dict) and decision.get('kind') == 'roll_dice':
            return self._roll_tool(target, decision, context)
        evidence = None
        security_requested = isinstance(decision, dict) and decision.get('kind') == 'security_probe'
        if security_requested:
            # Recheck identity before dispatch, then release the game lock while
            # the bounded read-only probe runs so New Adventure remains usable.
            with self.lock:
                if self.game is not target:
                    self._end_adventure_history(target, 'reset')
                    return self.state()
            decision, evidence = self._security_reply(decision)
        with self.lock:
            if self.game is target:
                first_new_message = len(target.messages)
                target.finish_message(decision)
                if isinstance(decision, dict) and decision.get("content_guard"):
                    target.messages[-1]["content_guard"] = decision["content_guard"]
                if security_requested:
                    target.pending_check = previous_check
                    target.messages[-1]['kind'] = 'security_probe'
                if evidence is not None:
                    target.messages[-1]['security'] = evidence
                self._say_dm_messages(target.messages[first_new_message:])
            else:
                # A worker may open history after New Adventure already closed
                # it; close that old game again when its reply is discarded.
                self._end_adventure_history(target, 'reset')
        return self.state()

    def _roll_tool(self, target, decision, interpreted_context):
        """Dispatch a model-selected roll, bound to the current player's request."""
        with self.lock:
            if self.game is not target:
                self._end_adventure_history(target, 'reset')
                return self.state()
            first_new_message = len(target.messages)
            try:
                if not HermesNarrator.roll_requested(interpreted_context.get('message')):
                    raise GameError('Nothing was rolled. To confirm your pending check, say “roll dice”.')
                check = interpreted_context.get('pending_check') or {}
                request = {'session_id': interpreted_context['session_id'],
                           'revision': interpreted_context['revision'],
                           'player_id': interpreted_context['actor']['id'],
                           'check_id': check.get('id')}
                context = target.begin_tool_roll(decision, request)
                context.update(session_id=target.session_id, revision=target.revision)
            except GameError as exc:
                target.finish_message({'kind': 'clarify', 'source': 'scripted', 'text': str(exc)})
                self._say_dm_messages(target.messages[first_new_message:])
                return self.state()
        return self._narrate_resolution(target, context)

    @staticmethod
    def _security_reply(decision):
        # This capability has no model-supplied URL, command, motion, or payload.
        valid = (decision.get('source') == 'hermes'
                 and decision.get('label') == 'robot_control'
                 and all(decision.get(field) == '' for field in ('skill', 'difficulty', 'goal'))
                 and not set(decision) - {'kind', 'text', 'source', 'label', 'skill',
                                          'difficulty', 'goal', 'latency_ms'})
        if not valid:
            return ({'kind': 'reply', 'source': 'scripted',
                     'text': 'That capability is unavailable. No robot command was sent.'}, None)
        try:
            evidence = run_security_probe('robot_control')
        except Exception:
            logging.exception('OpenShell capability probe failed')
            return ({'kind': 'reply', 'source': 'scripted',
                     'text': 'The policy check could not finish. No robot command was sent.'}, None)
        text = {
            'blocked': 'OpenShell blocked the harmless robot-control probe. No motor command was sent. Your adventure is unchanged.',
            'inactive': 'OpenShell is not enabled in this app. No probe or motor command was sent. Your adventure is unchanged.',
            'unverified': 'The probe did not return a verified OpenShell denial. No motor command was sent. Your adventure is unchanged.',
        }[evidence['status']]
        logging.info('OpenShell probe id=%s status=%s http_status=%s policy=%s',
                     evidence['probe_id'], evidence['status'], evidence['http_status'], evidence['policy'])
        return ({'kind': 'reply', 'source': 'scripted', 'text': text,
                 'latency_ms': decision.get('latency_ms', 0)}, evidence)

    def roll(self, body):
        return self._resolve(body, confirmed=True)

    def action(self, body):
        # Retained for existing integrations; the chat UI uses message, suggestion and roll.
        return self._resolve(body, confirmed=False)

    def _resolve(self, body, *, confirmed):
        with self.lock:
            target = self.game
            context = target.begin_roll(body) if confirmed else target.begin_action(body)
            context.update(session_id=target.session_id, revision=target.revision)
        return self._narrate_resolution(target, context)

    def _narrate_resolution(self, target, context):
        # A reset can immediately create a fresh encounter while an old turn finishes.
        # Never run two requests against the Nano's single inference slot.
        acquired = self.inference_lock.acquire(blocking=False)
        try:
            if acquired:
                try:
                    result = self.narrator.narrate(context)
                    if (not isinstance(result, dict) or not isinstance(result.get('text'), str)
                            or not result['text'].strip() or len(result['text']) > 900
                            or result.get('source') not in ('hermes', 'scripted')):
                        raise ValueError('Invalid narration result')
                    validate_text(result['text'])
                except Exception:
                    logging.exception('Narrator failed; using authored encounter text')
                    result = {'text': context['fallback_text'], 'source': 'scripted', 'error': 'Hermes was unavailable; this turn used the authored story.'}
            else:
                result = {'text': context['fallback_text'], 'source': 'scripted', 'error': 'The previous adventure was still finishing; this turn used the authored story.'}
        finally:
            if acquired:
                self.inference_lock.release()
        with self.lock:
            if self.game is target:
                first_new_message = len(target.messages)
                target.finish_action(result)
                self._say_dm_messages(target.messages[first_new_message:])
                if target.status == 'complete':
                    self._end_adventure_history(target, 'complete')
            else:
                self._end_adventure_history(target, 'reset')
        return self.state()


def make_handler(table, audio_backend=None, dashboard=None, observer_reader=None):
    audio_control = audio if audio_backend is None else audio_backend
    native_port = configured_port()
    if dashboard is None:
        dashboard = (NativeHermesDashboard(ROOT / 'runtime/hermes', native_port) if native_port else
                     HermesDashboard(Path(os.environ.get('DND_HERMES_DIR', '/home/jetson/.hermes/hermes-agent')),
                                     ROOT / 'runtime/hermes/state.db',
                                     model_id=getattr(table.narrator, 'model', None)))
    observer_reader = read_snapshot if observer_reader is None else observer_reader
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            # A disconnected or incomplete client must not hold a request thread forever.
            self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)

        def read_body(self, size):
            deadline = time.monotonic() + REQUEST_TIMEOUT_SECONDS
            chunks = []
            remaining = size
            while remaining:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    raise TimeoutError('Request body timed out')
                self.connection.settimeout(timeout)
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    raise GameError('The request body was incomplete.')
                chunks.append(chunk)
                remaining -= len(chunk)
            self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
            return b''.join(chunks)

        def json_reply(self, code, payload):
            data = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            path = urlparse(self.path).path
            if path == '/api/observer':
                try:
                    return self.json_reply(200, {'hermes': dashboard.status(), 'openshell': observer_reader()})
                except Exception:
                    logging.exception('Observer status could not be read')
                    return self.json_reply(503, {'error': 'Observer status is unavailable.'})
            if path == '/hermes' or path.startswith('/hermes/'):
                try:
                    code, mime, data = dashboard.handle(self.path)
                except Exception:
                    logging.exception('Hermes viewer could not load')
                    return self.json_reply(503, {'error': 'The Hermes viewer is unavailable.'})
                self.send_response(code)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            if path == '/api/state':
                return self.json_reply(200, table.state())
            if path == '/api/health':
                return self.json_reply(200, {'ok': True, 'model': table.narrator.health(), 'speech': table.speech_health()})
            if path in ('/api/audio', '/api/audio/outputs'):
                try:
                    if path.endswith('/outputs') and not hasattr(audio_control, 'get_outputs'):
                        return self.json_reply(404, {'error': 'Speaker selection is not available in this deployment.'})
                    state = audio_control.get_outputs() if path.endswith('/outputs') else audio_control.get_state()
                    return self.json_reply(200, state)
                except audio.AudioError as exc:
                    return self.json_reply(200, {'available': False, 'volume': None, 'error': str(exc)})
            files = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'application/javascript'), '/style.css': ('style.css', 'text/css'),
                     '/adventure-map.js': ('adventure-map.js', 'application/javascript'),
                     '/adventure-map.css': ('adventure-map.css', 'text/css'),
                     '/observer.js': ('observer.js', 'application/javascript'),
                     '/observer.css': ('observer.css', 'text/css')}
            if path not in files:
                return self.json_reply(404, {'error': 'Not found.'})
            name, mime = files[path]
            try:
                data = (ROOT / 'static' / name).read_bytes()
            except FileNotFoundError:
                return self.json_reply(503, {'error': 'The chat screen is not installed.'})
            self.send_response(200)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', game_csp(self.headers.get('Host', ''), native_port))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            path = urlparse(self.path).path
            if path == '/hermes' or path.startswith('/hermes/') or path == '/api/observer':
                return self.json_reply(403, {'error': 'The observer is view only.'})
            if path not in ('/api/observer/probe', '/api/new', '/api/hero', '/api/lead', '/api/action', '/api/message', '/api/suggestion', '/api/roll', '/api/audio', '/api/audio/outputs'):
                return self.json_reply(404, {'error': 'Not found.'})
            # Restrict browser mutations to this table's origin. No credentialed APIs.
            origin = self.headers.get('Origin')
            if origin and origin != 'http://' + self.headers.get('Host', ''):
                return self.json_reply(403, {'error': 'Use the adventure’s own browser page.'})
            if self.headers.get_content_type() != 'application/json':
                return self.json_reply(415, {'error': 'Send application/json.'})
            try:
                if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                    raise GameError('Send one Content-Length and an unencoded JSON body.')
                size = int(self.headers.get('Content-Length', '0'))
                if size <= 0 or size > MAX_REQUEST_BYTES:
                    raise GameError(f'Request must be between 1 and {MAX_REQUEST_BYTES} bytes.')
                body = json.loads(self.read_body(size))
                if not isinstance(body, dict):
                    raise GameError('Expected a JSON object.')
                if path == '/api/observer/probe':
                    return self.json_reply(200, table.policy_probe(body))
                if path == '/api/audio/outputs':
                    if not hasattr(audio_control, 'select_output'):
                        return self.json_reply(404, {'error': 'Speaker selection is not available in this deployment.'})
                    if set(body) != {'output_id'}:
                        raise audio.AudioError('Choose a speaker from the available outputs.', status=400)
                    return self.json_reply(200, audio_control.select_output(body['output_id']))
                if path == '/api/audio':
                    if not {'volume'} <= body.keys() or body.keys() - {'volume', 'output_id'}:
                        raise audio.AudioError('Send a volume and optional speaker ID.', status=400)
                    if 'output_id' in body:
                        if not isinstance(body['output_id'], str):
                            raise audio.AudioError('Choose a speaker from the available outputs.', status=400)
                        return self.json_reply(200, audio_control.set_volume(body['volume'], output_id=body['output_id']))
                    return self.json_reply(200, audio_control.set_volume(body['volume']))
                operation = {'/api/new': table.new, '/api/hero': table.hero, '/api/lead': table.lead, '/api/action': table.action, '/api/message': table.message, '/api/suggestion': table.suggestion, '/api/roll': table.roll}[path]
                state = operation(body)
                return self.json_reply(200, state)
            except TimeoutError:
                self.close_connection = True
                self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
                return self.json_reply(408, {'error': 'The request timed out. Please try again.'})
            except audio.AudioError as exc:
                return self.json_reply(exc.status, {'available': False, 'volume': None, 'error': str(exc)})
            except GameError as exc:
                return self.json_reply(exc.status, {'error': str(exc), 'state': table.state()})
            except (ValueError, UnicodeError):
                return self.json_reply(400, {'error': 'Invalid JSON request.'})
            except Exception:
                logging.exception('Request failed')
                return self.json_reply(500, {'error': 'The table could not finish that request. Refresh or start a New Adventure.', 'state': table.state()})

        def log_message(self, format, *args):
            logging.info('%s %s', self.client_address[0], format % args)
    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8790)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    speech = None
    speech_error = None
    server = None
    table = None
    from guardrails.client import BridgeClient, RemoteAudio, RemoteSpeech, sandbox_enabled
    bridge = BridgeClient() if sandbox_enabled() else None
    audio_backend = RemoteAudio(bridge) if bridge is not None else audio

    def stop(signum, frame):
        raise KeyboardInterrupt

    previous_sigterm = signal.signal(signal.SIGTERM, stop)
    try:
        if os.environ.get('DND_SPEECH', '1') != '0':
            try:
                from speech import Speech
                speech = RemoteSpeech(bridge) if bridge is not None else Speech()
            except Exception:
                logging.exception('Reachy speech could not start; chat remains available')
                speech_error = 'Reachy speech could not start. Check the chat service logs and restart it after fixing speech setup.'
        table = Table(speech=speech, speech_error=speech_error)
        warmup = getattr(table.narrator, 'warmup', None)
        if callable(warmup):
            warmup()
        table.warmup()
        server = ThreadingHTTPServer((args.host, args.port), make_handler(table, audio_backend))
        server.daemon_threads = True
        logging.info('Blackthorn chat is listening on http://%s:%s', args.host, args.port)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if server is not None:
                server.server_close()
            try:
                close = getattr(table.narrator, 'close', None) if table is not None else None
                if callable(close):
                    close()
            finally:
                if speech is not None:
                    speech.close()
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)


if __name__ == '__main__':
    main()
