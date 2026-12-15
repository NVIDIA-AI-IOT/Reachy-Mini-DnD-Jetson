#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check party-start speech through an isolated browser table without hardware."""
import json
import os
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
(ROOT / 'runtime').mkdir(exist_ok=True)
sys.path.insert(0, str(ROOT))
from app import ADVENTURE_WELCOME, Table, make_handler
from engine import SCENES
from tests.test_speech_hooks import FakeSpeech
from tests.test_conversation import ConversationNarrator
from playwright.sync_api import sync_playwright

speech = FakeSpeech()
table = Table(ConversationNarrator(), speech)
server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(table))
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
url = f'http://127.0.0.1:{server.server_port}'
report = {'passed': False, 'isolated': True, 'public_game_touched': False, 'hardware_used': False, 'checks': [], 'js_errors': [], 'console_errors': [], 'failed_requests': []}

def record(name):
    state = table.state()
    report['checks'].append({'name': name, 'status': state['status'], 'speech_calls': len(speech.calls), 'session_id': state['session_id'], 'hero_classes': [p['hero'] for p in state['players']]})

def assert_openings(*session_ids):
    expected = [(session_id, text) for session_id in session_ids
                for text in (ADVENTURE_WELCOME, SCENES[0])]
    assert speech.calls == expected, speech.calls
    assert speech.cues == ['welcome', 'speaking'] * len(session_ids), speech.cues

def click_with_reply(page, target, path):
    with page.expect_response(lambda response: response.url == url + path and response.request.method == 'POST') as pending:
        target.click()
    response = pending.value
    assert response.status == 200, response.text()
    page.wait_for_load_state('networkidle')
    return response.json()

try:
    # Audio status is stubbed too: this test has no reason to query the USB mixer.
    with patch('app.audio.get_state', return_value={'available': True, 'volume': 100, 'muted': False}), \
         patch('app.audio.get_outputs', return_value={'selected': 'reachy', 'outputs': [{'id': 'reachy', 'label': 'Reachy Mini'}], 'available': True, 'volume': 100, 'muted': False}), \
         patch('app.audio.select_output', side_effect=AssertionError('Hardware speaker selection is disabled in this fixture')), \
         patch('app.audio.set_volume', side_effect=AssertionError('Hardware audio writes are disabled in this fixture')), \
         sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get('DND_TEST_CHROMIUM'), headless=True, args=['--no-sandbox'])
        page = browser.new_page(viewport={'width': 1600, 'height': 1100})
        page.on('response', lambda response: report['failed_requests'].append({'url':response.url, 'status':response.status}) if response.status >= 400 else None)
        page.on('pageerror', lambda error: report['js_errors'].append(str(error)))
        page.on('console', lambda message: report['console_errors'].append({'text': message.text, 'location': message.location}) if message.type == 'error' else None)
        page.goto(url, wait_until='networkidle')
        report['initial_dom_controls'] = page.locator('button, input, select, summary').evaluate_all('(els) => els.map(e => ({tag:e.tagName,id:e.id,text:e.textContent.trim(),label:e.getAttribute("aria-label")}))')
        print(json.dumps({'dom_controls': report['initial_dom_controls']}, ensure_ascii=False))
        assert_openings()
        record('Page load stays quiet')

        if not page.locator('#party-setup').evaluate('(e) => e.open'):
            page.locator('#party-setup summary').click()
        page.locator('#player-count').select_option('2')
        # Inspect dynamically created name inputs before using their labels.
        report['name_inputs'] = page.locator('#name-fields input').evaluate_all('(els) => els.map(e => ({id:e.id,value:e.value}))')
        print(json.dumps({'name_inputs': report['name_inputs']}, ensure_ascii=False))
        page.locator('#player-name-1').fill('Adi')
        page.locator('#player-name-2').fill('Mira')
        state = click_with_reply(page, page.get_by_role('button', name='Start adventure', exact=True), '/api/new')
        assert state['status'] == 'setup'
        started_session = state['session_id']
        assert_openings(started_session)
        assert state['last_roll'] is None and state['action_count'] == 0
        record('Party Start queues the welcome cue, then scene narration, before hero selection')
        report['hero_buttons'] = page.locator('#hero-choices button').evaluate_all('(els) => els.map(e => ({hero:e.dataset.heroId,text:e.textContent}))')
        state = click_with_reply(page, page.locator('#hero-choices button[data-hero-id="fighter"]'), '/api/hero')
        assert state['status'] == 'setup'
        assert_openings(started_session)
        assert page.get_by_role('combobox', name='Player choosing a hero').input_value() == '2'
        state = click_with_reply(page, page.locator('#hero-choices button[data-hero-id="wizard"]'), '/api/hero')
        assert state['status'] == 'active'
        assert_openings(started_session)
        assert [p['hero'] for p in state['players']] == ['fighter', 'wizard']
        record('Both heroes selected; opening does not repeat')
        for _ in range(3):
            assert page.request.get(url + '/api/state').status == 200
        page.reload(wait_until='networkidle')
        assert_openings(started_session)
        assert page.locator('#hero-class').inner_text() == 'Adi · Fighter'
        record('State polling and page reload do not repeat speech')
        old_session = table.game.session_id
        state = click_with_reply(page, page.get_by_role('button', name='New Adventure', exact=False), '/api/new')
        assert state['session_id'] != old_session and state['status'] == 'setup'
        assert_openings(started_session)
        record('New Adventure resets quietly')

        if not page.locator('#party-setup').evaluate('(e) => e.open'):
            page.locator('#party-setup summary').click()
        state = click_with_reply(page, page.get_by_role('button', name='Start adventure', exact=True), '/api/new')
        assert state['status'] == 'setup'
        assert state['session_id'] != started_session
        assert_openings(started_session, state['session_id'])
        record('Start again queues exactly one welcome and scene in a fresh session')
        assert not report['js_errors'], report['js_errors']
        assert not report['console_errors'], report['console_errors']
        assert table.narrator.interpretations == [] and table.narrator.narrations == []
        report['spoken_openings'] = [{'session_id': session, 'text': text, 'cue': cue}
                                     for (session, text), cue in zip(speech.calls, speech.cues)]
        report['passed'] = True
        browser.close()
finally:
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)
    output = ROOT / 'runtime/start-intro-browser-check.json'
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n')
    print(json.dumps({key: report[key] for key in ('passed', 'checks', 'js_errors', 'console_errors')}, indent=2))
