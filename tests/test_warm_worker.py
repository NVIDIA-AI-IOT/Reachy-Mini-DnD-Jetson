# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Warm subprocess lifecycle and isolation, using fake agents and no model calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import patch

from hermes.narrator import HermesNarrator, ROOT
from hermes.session_history import request_metadata
from hermes.worker_process import WarmWorker, WorkerProtocolError


ECHO_SERVER = '''
import json, os, sys, time
print('{"ready":1}', flush=True)
for line in sys.stdin:
    request = json.loads(line)
    if request.get('command'):
        result = {'ack': True}
    else:
        result = {'text': request['payload'].get('text', 'Ready.'), 'pid': os.getpid()}
    print(json.dumps({'id': request['id'], 'result': result, 'timings': {}}), flush=True)
    if request.get('command') == 'shutdown':
        break
'''


class WarmWorkerTests(unittest.TestCase):
    def worker(self, script=ECHO_SERVER):
        worker = WarmWorker([sys.executable, '-u', '-c', textwrap.dedent(script)], cwd=ROOT,
                            env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        self.addCleanup(lambda: worker.stop(close=True))
        return worker

    def request(self, worker, text='Hello.', timeout=2):
        return worker.request({'task': 'narrate', 'text': text}, request_metadata({}, 'narrate'),
                              time.monotonic() + timeout)

    def test_reuses_one_process_and_graceful_close_reaps_it(self):
        worker = self.worker()
        first = self.request(worker, 'First.')
        process = worker.process
        second = self.request(worker, 'Second.')
        self.assertEqual(first['result']['pid'], second['result']['pid'])
        self.assertEqual(second['result']['text'], 'Second.')
        worker.close(time.monotonic() + 2)
        self.assertEqual(process.returncode, 0)
        self.assertTrue(process.stdout.closed)
        with self.assertRaises(WorkerProtocolError):
            self.request(worker)

    def test_import_prewarm_returns_without_waiting_and_readiness_is_honest(self):
        worker = self.worker("import time\ntime.sleep(.15)\n" + ECHO_SERVER)
        worker.start()
        self.assertFalse(worker.poll_ready())
        deadline = time.monotonic() + 2
        while not worker.poll_ready() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(worker.ready)
        self.assertEqual(self.request(worker)['result']['text'], 'Hello.')

    def test_slow_startup_uses_request_deadline_and_does_not_leak(self):
        worker = self.worker('import time; time.sleep(30)')
        worker.start()
        process = worker.process
        with self.assertRaises(subprocess.TimeoutExpired):
            self.request(worker, timeout=.1)
        self.assertIsNone(worker.process)
        self.assertLess(process.returncode, 0)
        self.assertTrue(process.stdout.closed)

    def test_timeout_discards_late_response_without_replaying_request(self):
        script = ECHO_SERVER.replace("result = {'text':", "time.sleep(30)\n        result = {'text':")
        worker = self.worker(script)
        worker.warmup(time.monotonic() + 2)
        process = worker.process
        with self.assertRaises(subprocess.TimeoutExpired):
            self.request(worker, timeout=.1)
        self.assertIsNone(worker.process)
        self.assertLess(process.returncode, 0)
        # A later explicit request may recover with a newly started process.
        worker.command = [sys.executable, '-u', '-c', ECHO_SERVER]
        recovered = self.request(worker, 'Fresh turn.')
        self.assertNotEqual(recovered['result']['pid'], process.pid)
        self.assertEqual(recovered['result']['text'], 'Fresh turn.')

    def test_malformed_mismatched_oversized_and_early_eof_fail_closed(self):
        variants = (
            "print('not json', flush=True)",
            "print(json.dumps({'id': 'stale', 'result': {'text': 'old'}, 'timings': {}}), flush=True)",
            "print('x' * 70000, flush=True)",
            "sys.exit(0)",
        )
        for response in variants:
            with self.subTest(response=response):
                worker = self.worker("import json, sys\nprint('{\"ready\":1}', flush=True)\nsys.stdin.readline()\n" + response)
                worker.warmup(time.monotonic() + 2)
                process = worker.process
                with self.assertRaises(WorkerProtocolError):
                    self.request(worker)
                self.assertIsNone(worker.process)
                self.assertIsNotNone(process.returncode)

    def test_close_interrupts_active_request_and_never_accepts_stale_output(self):
        worker = self.worker(ECHO_SERVER.replace("result = {'text':", "time.sleep(30)\n        result = {'text':"))
        worker.warmup(time.monotonic() + 2)
        process = worker.process
        errors = []
        started = threading.Event()

        def request():
            started.set()
            try:
                self.request(worker, timeout=3)
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=request)
        thread.start()
        self.assertTrue(started.wait(1))
        worker.stop(close=True)
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsNotNone(process.returncode)
        self.assertIsNone(worker.process)

    def test_reset_controls_wait_for_the_current_turn_and_keep_order(self):
        narrator = HermesNarrator()
        self.addCleanup(narrator.close)
        worker = self.worker()
        narrator._worker = worker
        worker.warmup(time.monotonic() + 2)
        narrator._lock.acquire()
        try:
            narrator.end_adventure('old-adventure', 'reset')
            self.assertEqual(len(narrator._pending_controls), 1)
            with patch.object(worker, 'control', wraps=worker.control) as control:
                narrator._flush_controls(worker, time.monotonic() + 2)
            self.assertEqual(control.call_args.args[:2],
                             ('end_adventure', {'session_id': 'old-adventure', 'reason': 'reset'}))
            self.assertEqual(narrator._pending_controls, [])
        finally:
            narrator._lock.release()


class WarmAgentIsolationTests(unittest.TestCase):
    def installation(self, directory):
        installation = Path(directory) / 'installed'
        (installation / 'agent').mkdir(parents=True)
        (installation / 'agent/__init__.py').write_text('')
        (installation / 'agent/agent_init.py').write_text('MINIMUM_CONTEXT_LENGTH = 65536\n')
        (installation / 'tools').mkdir()
        (installation / 'tools/__init__.py').write_text('')
        (installation / 'tools/skills_tool.py').write_text(textwrap.dedent('''
            import json, os
            from pathlib import Path
            def skill_view(name, preprocess=True):
                assert preprocess is False
                path = Path(os.environ['HERMES_HOME']) / 'skills' / name / 'SKILL.md'
                return json.dumps({'success': True, 'name': name, 'content': path.read_text(),
                    '_source_path': str(path), 'skill_dir': str(path.parent), 'setup_needed': False})
        '''))
        (installation / 'run_agent.py').write_text(textwrap.dedent('''
            import json, os
            from pathlib import Path
            def trace(value):
                with (Path(os.environ['HERMES_HOME']) / 'agent-events.jsonl').open('a') as output:
                    output.write(json.dumps(value) + '\\n')
            trace({'event': 'import'})
            class AIAgent:
                def __init__(self, **options):
                    self.used = False
                    self.tools = ['unexpected'] if os.environ.get('DND_TEST_UNEXPECTED_TOOLS') else []
                    self.options = options
                    trace({'event': 'init', 'max_tokens': options['max_tokens'],
                        'iterations': options['max_iterations'], 'tools': options['enabled_toolsets'],
                        'reasoning': options['reasoning_config'], 'overrides': options['request_overrides'],
                        'skip_memory': options['skip_memory'], 'skip_background_review': options['skip_background_review'],
                        'skip_context_files': options['skip_context_files'], 'load_soul_identity': options['load_soul_identity'],
                        'save_trajectories': options['save_trajectories']})
                    print('private initialization noise')
                def run_conversation(self, message, system_message):
                    assert self.used is False
                    self.used = True
                    assert self._disable_streaming is True
                    assert self._persist_disabled is True
                    assert self._cached_system_prompt == system_message
                    trace({'event': 'run', 'message': json.loads(message)})
                    response = 'Adi opens the gate.'
                    if self.options['max_tokens'] == 180:
                        response = json.dumps({'kind': 'reply', 'text': 'Mira waits.'})
                    return {'completed': True, 'final_response': response}
                def close(self):
                    trace({'event': 'close', 'used': self.used,
                        'persistence_disabled': self._persist_disabled, 'streaming_disabled': self._disable_streaming})
        '''))
        return installation

    def test_prewarm_closes_unused_agent_without_inference_or_history_and_isolates_turns(self):
        with tempfile.TemporaryDirectory(prefix='dnd-warm-agent-') as directory:
            installation = self.installation(directory)
            runtime = Path(directory) / 'runtime'
            environment = {**os.environ, 'DND_HERMES_DIR': str(installation), 'HERMES_HOME': str(runtime),
                           'DND_MODEL_URL': 'http://127.0.0.1:1/v1', 'DND_MODEL_NAME': 'test-model',
                           'PYTHONDONTWRITEBYTECODE': '1'}
            worker = WarmWorker([sys.executable, '-m', 'hermes.scripts.worker', '--serve'], cwd=ROOT, env=environment)
            try:
                worker.warmup(time.monotonic() + 4)
                trace = runtime / 'agent-events.jsonl'
                warmed = [json.loads(line) for line in trace.read_text().splitlines()]
                self.assertEqual([event['event'] for event in warmed], ['import', 'init', 'close'])
                self.assertFalse(warmed[-1]['used'])
                self.assertTrue(warmed[-1]['persistence_disabled'])
                self.assertTrue(warmed[-1]['streaming_disabled'])
                self.assertFalse((runtime / 'state.db').exists())
                first = worker.request({'task': 'narrate', 'actor': {'name': 'Adi'}, 'visible_secret': 'old clue'},
                                       request_metadata({'session_id': 'adventure-one'}, 'narrate'), time.monotonic() + 4)
                worker.control('end_adventure', {'session_id': 'adventure-one', 'reason': 'reset'}, time.monotonic() + 2)
                second = worker.request({'task': 'interpret', 'actor': {'name': 'Mira'}, 'message': 'Wait here.'},
                                        request_metadata({'session_id': 'adventure-two'}, 'interpret'), time.monotonic() + 4)
                worker.close(time.monotonic() + 6)
            finally:
                worker.stop(close=True)
            self.assertEqual(first['result'], {'text': 'Adi opens the gate.'})
            self.assertEqual(second['result']['decision']['text'], 'Mira waits.')
            events = [json.loads(line) for line in trace.read_text().splitlines()]
            self.assertEqual([event['event'] for event in events], ['import', 'init', 'close', 'init', 'run', 'close', 'init', 'run', 'close'])
            self.assertEqual([event['max_tokens'] for event in events if event['event'] == 'init'], [180, 80, 180])
            for event in events:
                if event['event'] == 'init':
                    self.assertEqual(event['iterations'], 1)
                    self.assertEqual(event['tools'], [])
                    self.assertTrue(event['skip_memory'])
                    self.assertTrue(event['skip_background_review'])
                    self.assertTrue(event['skip_context_files'])
                    self.assertFalse(event['load_soul_identity'])
                    self.assertFalse(event['save_trajectories'])
                    self.assertEqual(event['reasoning'], {'enabled': False, 'effort': 'none'})
                    self.assertFalse(event['overrides']['extra_body']['chat_template_kwargs']['enable_thinking'])
            self.assertEqual([event['used'] for event in events if event['event'] == 'close'], [False, True, True])
            self.assertTrue(all(event['persistence_disabled'] and event['streaming_disabled']
                                for event in events if event['event'] == 'close'))
            interpretation = next(event for event in events
                                  if event['event'] == 'init' and event['max_tokens'] == 180)
            schema = interpretation['overrides']['response_format']['json_schema']['schema']
            roll_branch = next(branch for branch in schema['anyOf']
                               if branch['properties']['kind']['enum'] == ['roll_dice'])
            self.assertFalse(roll_branch['additionalProperties'])
            self.assertEqual(set(roll_branch['required']), {'kind'})
            self.assertEqual(set(roll_branch['properties']), {'kind'})
            messages = [event['message'] for event in events if event['event'] == 'run']
            self.assertNotIn('visible_secret', messages[1])
            self.assertNotIn('history', messages[1])
            self.assertNotIn('session_id', messages[1])
            self.assertNotIn('request_id', messages[1])
            self.assertNotIn('task', messages[1])

    def test_prewarm_unexpected_tools_closes_agent_and_never_reports_ready(self):
        with tempfile.TemporaryDirectory(prefix='dnd-warm-rejected-') as directory:
            installation = self.installation(directory)
            runtime = Path(directory) / 'runtime'
            environment = {**os.environ, 'DND_HERMES_DIR': str(installation), 'HERMES_HOME': str(runtime),
                           'DND_MODEL_URL': 'http://127.0.0.1:1/v1', 'DND_MODEL_NAME': 'test-model',
                           'DND_TEST_UNEXPECTED_TOOLS': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
            worker = WarmWorker([sys.executable, '-m', 'hermes.scripts.worker', '--serve'], cwd=ROOT, env=environment)
            try:
                with self.assertRaises(WorkerProtocolError):
                    worker.warmup(time.monotonic() + 4)
                self.assertFalse(worker.ready)
                self.assertIsNone(worker.process)
                events = [json.loads(line) for line in (runtime / 'agent-events.jsonl').read_text().splitlines()]
                self.assertEqual([event['event'] for event in events], ['import', 'init', 'close'])
                self.assertFalse(events[-1]['used'])
                self.assertTrue(events[-1]['persistence_disabled'])
                self.assertFalse((runtime / 'state.db').exists())
            finally:
                worker.stop(close=True)
