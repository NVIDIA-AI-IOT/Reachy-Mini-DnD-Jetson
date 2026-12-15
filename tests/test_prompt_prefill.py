# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Prompt cache preparation remains invisible, bounded and subordinate to play."""
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from hermes.narrator import HermesNarrator, ROOT
from hermes.scripts.worker import DECISION_SCHEMA, prefill_prompt, run_turn
from hermes.session_history import request_metadata
from hermes.worker_process import WarmWorker, WorkerProtocolError
from tests import test_warm_worker as worker_fixtures


class BlockingWorker:
    ready = False
    process = None

    def __init__(self, *, fail=False):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.fail = fail
        self.stopped = False

    def prefill(self, payload, deadline):
        self.calls.append(('prefill', payload))
        self.started.set()
        if not self.release.wait(max(0, deadline - time.monotonic())):
            raise subprocess.TimeoutExpired('test prefill', 0)
        if self.fail:
            raise WorkerProtocolError('test warm failure')

    def request(self, payload, metadata, deadline):
        self.calls.append(('request', payload))
        return {'result': {'decision': {'kind': 'reply', 'text': 'The gate awaits.'}}, 'timings': {}}

    def stop(self, *, close=False):
        self.stopped = True
        self.release.set()

    def close(self, deadline):
        self.stop(close=True)


class BackgroundPrefillTests(unittest.TestCase):
    def narrator(self, worker=None):
        narrator = HermesNarrator()
        narrator.scripted = False
        narrator._worker = worker or BlockingWorker()
        self.addCleanup(narrator.close)
        health = patch.object(narrator, 'health', return_value={'available': True})
        health.start()
        self.addCleanup(health.stop)
        return narrator, narrator._worker

    def wait_idle(self, narrator):
        deadline = time.monotonic() + 2
        while narrator._prefill_thread is not None and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertIsNone(narrator._prefill_thread)

    def request(self, narrator):
        return narrator._request({'message': 'What can I do?'}, time.monotonic(),
                                 task='interpret', budget=5000)

    def test_nonblocking_deduplicated_prefill_detaches_state_without_history(self):
        narrator, worker = self.narrator()
        context = {'health_scope': 'individual', 'actor': {'name': 'Mira', 'hp': 3},
                   'history': [{'role': 'dm', 'text': 'The gate awaits.'}], 'message': 'not a warm question'}
        original = copy.deepcopy(context)
        with patch('hermes.narrator.request_metadata') as history, patch.object(narrator, '_diagnose') as diagnose:
            self.assertTrue(narrator.prefill(context, key='adventure-one'))
            self.assertTrue(worker.started.wait(1))
            self.assertFalse(worker.release.is_set())
            self.assertFalse(narrator.prefill(context, key='adventure-one'))
            context['actor']['hp'] = 0
            context['history'].clear()
            warm = worker.calls[0][1]
            self.assertEqual(warm['actor']['hp'], 3)
            self.assertEqual(warm['history'], original['history'])
            self.assertEqual(warm['message'], '')
            self.assertEqual(list(warm)[-2:], ['message', 'task'])
            worker.release.set()
            self.wait_idle(narrator)
            self.assertFalse(narrator.prefill(original, key='adventure-one'))
            history.assert_not_called()
            diagnose.assert_not_called()

    def test_queued_adventure_snapshots_coalesce_to_latest(self):
        narrator, worker = self.narrator()
        narrator.prefill({'scene': 'setup'}, key='setup')
        self.assertTrue(worker.started.wait(1))
        narrator.prefill({'scene': 'outdated'}, key='old')
        narrator.prefill({'scene': 'gate'}, key='active')
        worker.release.set()
        self.wait_idle(narrator)
        self.assertEqual([payload['scene'] for kind, payload in worker.calls], ['setup', 'gate'])

    def test_player_request_waits_for_active_prefill_and_drops_queued_work(self):
        narrator, worker = self.narrator()
        narrator.prefill({'scene': 'setup'}, key='setup')
        self.assertTrue(worker.started.wait(1))
        narrator.prefill({'scene': 'gate'}, key='active')
        results = []
        turn = threading.Thread(target=lambda: results.append(self.request(narrator)))
        turn.start()
        deadline = time.monotonic() + 1
        while not narrator._foreground_pending and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertEqual(narrator._foreground_pending, 1)
        self.assertTrue(turn.is_alive())
        self.assertFalse(narrator.prefill({'scene': 'newer'}, key='later'))
        worker.release.set()
        turn.join(2)
        self.assertFalse(turn.is_alive())
        self.wait_idle(narrator)
        self.assertNotIn('error', results[0])
        self.assertEqual([kind for kind, _ in worker.calls], ['prefill', 'request'])
        self.assertEqual(narrator._foreground_pending, 0)

    def test_foreground_cannot_observe_unpublished_background_lock_ownership(self):
        narrator, worker = self.narrator()
        claimed, publish = threading.Event(), threading.Event()
        underlying = threading.Lock()

        class PausedAcquisition:
            def acquire(self, *args, **kwargs):
                acquired = underlying.acquire(*args, **kwargs)
                if acquired and threading.current_thread().name == 'hermes-prompt-prefill':
                    claimed.set()
                    publish.wait(2)
                return acquired
            def release(self):
                underlying.release()

        narrator._lock = PausedAcquisition()
        results = []
        turn = threading.Thread(target=lambda: results.append(self.request(narrator)))
        try:
            narrator.prefill({}, key='setup')
            self.assertTrue(claimed.wait(1))
            # Pause exactly in the former race window: model lock acquired,
            # active flag not yet published. Admission must be protected by
            # state ownership throughout this window, not rely on scheduling.
            exposed = narrator._state_lock.acquire(blocking=False)
            if exposed:
                narrator._state_lock.release()
            turn.start()
            publish.set()
            self.assertTrue(worker.started.wait(1))
            worker.release.set()
            turn.join(2)
            self.wait_idle(narrator)
            self.assertFalse(exposed, 'Foreground could observe unpublished prefill ownership')
            self.assertFalse(turn.is_alive())
            self.assertNotIn('error', results[0])
            self.assertEqual([kind for kind, _ in worker.calls], ['prefill', 'request'])
        finally:
            publish.set()
            worker.release.set()
            if turn.ident is not None:
                turn.join(2)

    def test_real_concurrent_turn_still_fails_busy_without_worker_overlap(self):
        narrator, worker = self.narrator()
        narrator._lock.acquire()
        try:
            result = self.request(narrator)
        finally:
            narrator._lock.release()
        self.assertIn('busy', result['error'])
        self.assertEqual(worker.calls, [])
        self.assertEqual(narrator._foreground_pending, 0)

    def test_failed_prefill_does_not_fail_or_record_the_next_real_turn(self):
        narrator, worker = self.narrator(BlockingWorker(fail=True))
        with patch('hermes.narrator.request_metadata', wraps=request_metadata) as history:
            narrator.prefill({}, key='setup')
            self.assertTrue(worker.started.wait(1))
            worker.release.set()
            self.wait_idle(narrator)
            self.assertNotIn('setup', narrator._prefill_completed)
            history.assert_not_called()
            self.assertNotIn('error', self.request(narrator))
            self.assertEqual(history.call_count, 1)

    def test_wait_is_part_of_existing_player_deadline(self):
        narrator, worker = self.narrator()
        narrator.prefill({}, key='setup')
        self.assertTrue(worker.started.wait(1))
        narrator.timeout = .05
        started = time.monotonic()
        result = self.request(narrator)
        self.assertLess(time.monotonic() - started, .3)
        self.assertIn('time limit', result['error'])
        self.assertEqual([kind for kind, _ in worker.calls], ['prefill'])
        self.assertEqual(narrator._foreground_pending, 0)
        worker.release.set()
        self.wait_idle(narrator)

    def test_shutdown_interrupts_prefill_clears_queue_and_rejects_more_work(self):
        narrator, worker = self.narrator()
        narrator.prefill({}, key='setup')
        self.assertTrue(worker.started.wait(1))
        narrator.prefill({'scene': 'gate'}, key='active')
        narrator.close()
        self.wait_idle(narrator)
        self.assertTrue(worker.stopped)
        self.assertEqual(len(worker.calls), 1)
        self.assertFalse(narrator.prefill({}, key='new'))

    def test_disabled_or_oversized_context_does_not_start_model_work(self):
        narrator, worker = self.narrator()
        narrator.scripted = True
        self.assertFalse(narrator.prefill({}))
        narrator.scripted = False
        self.assertFalse(narrator.prefill({'scene': 'x' * 6000}))
        self.assertEqual(worker.calls, [])


class PrefillTransportTests(unittest.TestCase):
    def environment(self):
        return patch.dict(os.environ, {'DND_MODEL_URL': 'http://127.0.0.1:1/v1',
                                      'DND_MODEL_NAME': 'test-model', 'DND_MODEL_API_KEY': 'test-only'})

    def test_exact_interpretation_prompt_one_token_no_history_or_continuation(self):
        seen = {}

        class Agent:
            def __init__(self, **kwargs):
                self.tools = []
            def run_conversation(self, message, system_message):
                seen['messages'] = [{'role': 'system', 'content': system_message},
                                    {'role': 'user', 'content': message}]
                return {'completed': True, 'final_response': '{"kind":"reply","text":"Ready."}'}
            def close(self):
                pass

        payload = {'runtime_info': {'agent': 'Hermes Agent'}, 'scene': 'gate', 'message': '', 'task': 'interpret'}
        prepared = (Agent, {'interpret': ('Trusted game instructions.', [])})
        truncated = json.dumps({'choices': [{'finish_reason': 'length', 'message': {'content': '{'}}]}).encode()
        with self.environment(), patch('hermes.scripts.worker.urlopen', return_value=io.BytesIO(truncated)) as http, \
                patch('hermes.scripts.worker.RequestHistory.start') as history:
            result = prefill_prompt(payload, prepared)
            self.assertEqual(result, {'prefilled': True})
            self.assertEqual(http.call_count, 1)
            history.assert_not_called()
            request = http.call_args.args[0]
            body = json.loads(request.data)
            run_turn(payload, {}, prepared)
            history.assert_not_called()
        self.assertEqual(body['messages'], seen['messages'])
        self.assertEqual(body['max_tokens'], 1)
        self.assertFalse(body['stream'])
        self.assertFalse(body['chat_template_kwargs']['enable_thinking'])
        self.assertEqual(body['response_format']['json_schema']['schema'], DECISION_SCHEMA)
        self.assertNotIn('tools', body)
        self.assertEqual(payload['task'], 'interpret')

    def test_http_failure_is_not_retried(self):
        with self.environment(), patch('hermes.scripts.worker.urlopen', side_effect=HTTPError('local', 429, 'busy', {}, None)) as http:
            with self.assertRaises(HTTPError):
                prefill_prompt({'task': 'interpret'}, (None, {'interpret': ('Rules', [])}))
        self.assertEqual(http.call_count, 1)

    def test_prefill_protocol_preserves_worker_and_creates_no_session(self):
        with tempfile.TemporaryDirectory(prefix='dnd-prefill-') as directory:
            installation = worker_fixtures.WarmAgentIsolationTests().installation(directory)
            runtime = Path(directory) / 'runtime'
            # A deterministic local fake URL opener avoids a real model/network.
            (installation / 'sitecustomize.py').write_text(
                "import io, urllib.request\n"
                "urllib.request.urlopen = lambda *a, **k: io.BytesIO(b'{\"choices\":[{\"finish_reason\":\"length\",\"message\":{\"content\":\"{\"}}]}')\n")
            environment = {**os.environ, 'DND_HERMES_DIR': str(installation), 'HERMES_HOME': str(runtime),
                           'DND_MODEL_URL': 'http://127.0.0.1:1/v1', 'DND_MODEL_NAME': 'test-model',
                           'PYTHONPATH': str(installation), 'PYTHONDONTWRITEBYTECODE': '1'}
            worker = WarmWorker([sys.executable, '-m', 'hermes.scripts.worker', '--serve'], cwd=ROOT, env=environment)
            try:
                worker.prefill({'task': 'interpret', 'message': ''}, time.monotonic() + 4)
                process = worker.process
                self.assertFalse((runtime / 'state.db').exists())
                events = [json.loads(line) for line in (runtime / 'agent-events.jsonl').read_text().splitlines()]
                self.assertEqual([item['event'] for item in events], ['import', 'init', 'close'])
                response = worker.request({'task': 'interpret', 'message': 'Ready?'},
                                          request_metadata({}, 'interpret'), time.monotonic() + 4)
                self.assertEqual(response['result']['decision']['text'], 'Mira waits.')
                self.assertIs(worker.process, process)
                worker.close(time.monotonic() + 4)
            finally:
                worker.stop(close=True)


    def test_failed_prefill_keeps_protocol_usable_and_does_not_create_history(self):
        with tempfile.TemporaryDirectory(prefix='dnd-prefill-error-') as directory:
            installation = worker_fixtures.WarmAgentIsolationTests().installation(directory)
            runtime = Path(directory) / 'runtime'
            (installation / 'sitecustomize.py').write_text(
                "import urllib.request, urllib.error\n"
                "def fail(*a, **k):\n"
                "    raise urllib.error.HTTPError('local', 429, 'busy', {}, None)\n"
                "urllib.request.urlopen = fail\n")
            environment = {**os.environ, 'DND_HERMES_DIR': str(installation), 'HERMES_HOME': str(runtime),
                           'DND_MODEL_URL': 'http://127.0.0.1:1/v1', 'DND_MODEL_NAME': 'test-model',
                           'PYTHONPATH': str(installation), 'PYTHONDONTWRITEBYTECODE': '1'}
            worker = WarmWorker([sys.executable, '-m', 'hermes.scripts.worker', '--serve'], cwd=ROOT, env=environment)
            try:
                worker.warmup(time.monotonic() + 4)
                process = worker.process
                with self.assertRaises(WorkerProtocolError):
                    worker.prefill({'task': 'interpret', 'message': ''}, time.monotonic() + 4)
                self.assertIs(worker.process, process)
                self.assertTrue(worker.ready)
                self.assertFalse((runtime / 'state.db').exists())
                result = worker.request({'task': 'interpret', 'message': 'Ready?'},
                                        request_metadata({}, 'interpret'), time.monotonic() + 4)
                self.assertEqual(result['result']['decision']['text'], 'Mira waits.')
                self.assertIs(worker.process, process)
                worker.close(time.monotonic() + 4)
            finally:
                worker.stop(close=True)


if __name__ == '__main__':
    unittest.main()
