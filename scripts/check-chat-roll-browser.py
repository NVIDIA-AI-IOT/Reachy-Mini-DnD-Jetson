#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise authoritative chat rolls in the real UI/API with an inert narrator.

Uses deterministic dice and a loopback table; no model, robot, speaker or external
services are contacted. This verifies tool-to-UI behavior, not model quality.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chromium', default=os.environ.get('DND_TEST_CHROMIUM'))
    parser.add_argument('--output', type=Path, default=ROOT / 'runtime/chat-roll-browser-check')
    args = parser.parse_args()
    from app import Table, make_handler
    from engine import Encounter
    from playwright.sync_api import sync_playwright

    class Narrator:
        def __init__(self):
            self.mode = 'roll_dice'
            self.interpreting = threading.Event()
            self.interpret_release = threading.Event()
            self.interpret_release.set()
            self.narrating = threading.Event()
            self.narrate_release = threading.Event()
            self.narrate_release.set()

        def health(self):
            return {'available': True, 'mode': 'hermes', 'name': 'Nemotron UI fixture'}

        def interpret(self, context):
            self.interpreting.set()
            if not self.interpret_release.wait(timeout=12):
                raise TimeoutError('Fixture interpretation was not released')
            if self.mode == 'reply':
                return {'kind': 'reply', 'text': 'Your offered check is still ready.', 'source': 'hermes'}
            return {'kind': 'roll_dice', 'text': 'Rolling the pending D20 check.',
                    'check_id': context['pending_check']['id'], 'source': 'hermes'}

        def narrate(self, context):
            self.narrating.set()
            if not self.narrate_release.wait(timeout=12):
                raise TimeoutError('Fixture narration was not released')
            return {'text': context['fallback_text'], 'source': 'hermes'}

    class Audio:
        @staticmethod
        def get_outputs():
            return {'selected': 'reachy', 'outputs': [{'id': 'reachy', 'label': 'Reachy Mini'}],
                    'available': False, 'volume': None, 'muted': False, 'error': 'Audio disabled for this test.'}

    class Dashboard:
        @staticmethod
        def status():
            return {'available': False, 'mode': 'readonly'}

    narrator = Narrator()
    table = Table(narrator, speech=None)
    posts, rolls = [], []
    fixture = {'drop_message_response': False}
    report = {'passed': False, 'fixture_only': True, 'checks': [], 'errors': [], 'screenshots': []}

    class Handler(make_handler(table, Audio(), dashboard=Dashboard())):
        def log_message(self, *args):
            pass

        def do_POST(self):
            posts.append(urlparse(self.path).path)
            return super().do_POST()

        def json_reply(self, status, data):
            if self.path == '/api/message' and fixture['drop_message_response']:
                fixture['drop_message_response'] = False
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            return super().json_reply(status, data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    args.output.mkdir(parents=True, exist_ok=True)

    def check(condition, description):
        assert condition, description
        report['checks'].append(description)

    def idle(page):
        page.wait_for_function('()=>document.querySelector("#waiting").hidden', timeout=8000)

    def new_fixture(value=1):
        narrator.mode = 'roll_dice'
        narrator.interpreting.clear(); narrator.interpret_release.set()
        narrator.narrating.clear(); narrator.narrate_release.set()
        fixture['drop_message_response'] = False
        posts.clear(); rolls.clear()

        def roller():
            rolls.append(value)
            return value

        with table.lock:
            table.game = Encounter(2, names=['Ada', 'Ben'], heroes=['fighter', 'wizard'], roller=roller)
        current = table.state()
        table.suggestion({'session_id': current['session_id'], 'revision': current['revision'],
                          'player_id': '1', 'action_id': 'shield'})

    def load(page):
        page.goto(f'http://127.0.0.1:{server.server_port}/')
        page.wait_for_load_state('networkidle')
        page.evaluate('''() => {
          window.rollAnimations = 0;
          let rolling = document.querySelector('#dice-tray').classList.contains('rolling');
          new MutationObserver(() => {
            const current = document.querySelector('#dice-tray').classList.contains('rolling');
            if (current && !rolling) window.rollAnimations++;
            rolling = current;
          }).observe(document.querySelector('#dice-tray'), {attributes:true, attributeFilter:['class']});
        }''')

    def send(page, text='roll dice'):
        page.locator('#action-text').fill(text)
        page.locator('#send-button').click()

    def result(page, value):
        page.wait_for_function('value=>document.querySelector("#die-number").textContent===`D20 result: ${value}`', arg=value, timeout=6000)

    def wait_session(page, session):
        page.wait_for_function('session=>state?.session_id!==session && !requestPending && state?.status==="setup"', arg=session, timeout=6000)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=args.chromium,
                                         args=['--no-sandbox', '--disable-dev-shm-usage'])
            try:
                for width, height in [(1440, 1100), (390, 844)]:
                    new_fixture()
                    page = browser.new_page(viewport={'width': width, 'height': height}, reduced_motion='reduce')
                    page.on('pageerror', lambda error: report['errors'].append(str(error)))
                    load(page)
                    check('type “roll dice”' in page.locator('#dice-hint').inner_text(), 'Pending check explains chat rolls')
                    narrator.narrate_release.clear()
                    page.locator('#action-text').fill('roll dice')
                    check(not posts and not rolls, 'Typing does not roll or submit')
                    page.locator('#send-button').click()
                    result(page, 1)
                    check(narrator.narrating.is_set() and not narrator.narrate_release.is_set(), 'Authoritative result appears before narration finishes')
                    check(page.locator('#action-text').is_disabled() and page.locator('#send-button').is_disabled(), 'Duplicate chat submissions are disabled')
                    check('Describing the outcome' in page.locator('#waiting').inner_text(), 'UI distinguishes result narration from dice generation')
                    check(rolls == [1] and posts == ['/api/message'], 'One chat request resolves one server roll without posting /api/roll')
                    check(page.locator('#active-player').input_value() == '1', 'Acting hero remains selected during outcome narration')
                    check('HP 2 / 3' in page.locator('.hero-roster-item[data-player-id="1"]').inner_text(), 'Failed chat roll updates the acting hero’s HP')
                    check(page.locator('#pending-check').is_hidden(), 'Resolved check is cleared')
                    check(page.locator('.roll-event').count() == 1, 'One authoritative Dice event appears in chat')
                    detail = page.locator('.roll-event[data-tool="roll_dice"]')
                    detail.locator('summary').click()
                    check('Hermes · roll_dice' in detail.inner_text(), 'Dice details identify the actual executed Hermes tool')
                    narrator.narrate_release.set()
                    idle(page)
                    check(page.locator('#active-player').input_value() == '2', 'Next player is selected after the outcome finishes')
                    # Polling the same result must not restart its animation.
                    page.wait_for_timeout(2800)
                    check(page.evaluate('window.rollAnimations') == 1, 'Narration response and later polls do not animate the same roll twice')
                    check(page.locator('#action-text').input_value() == '', 'Successful chat submission clears the composer')
                    check(not page.evaluate('document.documentElement.scrollWidth>innerWidth+1'), 'Chat roll layout fits the viewport')
                    page.evaluate('''() => {
                      const notice=document.createElement('div'); notice.textContent='Isolated UI fixture — deterministic dice';
                      Object.assign(notice.style,{position:'fixed',top:'0',left:'0',right:'0',background:'#6b341e',color:'white',zIndex:'9999',padding:'4px',textAlign:'center'});
                      document.body.append(notice);
                    }''')
                    screenshot = args.output / f'chat-roll-{width}.png'
                    page.screenshot(path=str(screenshot), full_page=True)
                    report['screenshots'].append(str(screenshot))

                    # Direct die controls remain usable for the following hero.
                    page.locator('#choices button:not([disabled])').first.click(); idle(page)
                    narrator.narrating.clear(); narrator.narrate_release.clear()
                    page.locator('#dice-roll-button').click()
                    page.wait_for_function('()=>document.querySelectorAll(".roll-event").length===2', timeout=6000)
                    check(rolls == [1, 1] and posts.count('/api/roll') == 1, 'Direct roll button still resolves exactly one check')
                    check(page.locator('.roll-event[data-tool="roll_dice"]').count() == 1, 'Direct button rolls are not attributed to a Hermes tool')
                    narrator.narrate_release.set(); idle(page)

                    # Even these exact words do not spin a die without a server roll.
                    page.locator('#choices button:not([disabled])').first.click(); idle(page)
                    narrator.mode = 'reply'
                    previous = table.state()['pending_check']['id']
                    send(page); idle(page)
                    check(rolls == [1, 1] and page.evaluate('window.rollAnimations') == 2, 'Browser does not infer roll intent from chat text')
                    check(table.state()['pending_check']['id'] == previous, 'Non-tool conversation preserves the pending check')
                    page.close()

                page = browser.new_page(viewport={'width': 1440, 'height': 1100}, reduced_motion='reduce')
                page.on('pageerror', lambda error: report['errors'].append(str(error)))
                new_fixture(20); load(page)
                fixture['drop_message_response'] = True
                send(page)
                page.locator('#error-panel').wait_for(state='visible')
                page.locator('#retry-button').click()
                result(page, 20); idle(page)
                check(rolls == [20] and posts.count('/api/message') == 1 and '/api/roll' not in posts, 'Reconnect after a lost response reads the committed roll without rerolling')
                check(page.locator('.roll-event').count() == 1, 'Lost-response recovery displays one Dice event')

                # A reset may interrupt interpretation or outcome narration.
                for phase in ['interpretation', 'narration']:
                    new_fixture(20); load(page)
                    old_session = table.state()['session_id']
                    if phase == 'interpretation': narrator.interpret_release.clear()
                    else: narrator.narrate_release.clear()
                    send(page)
                    signal = narrator.interpreting if phase == 'interpretation' else narrator.narrating
                    check(signal.wait(2), f'Reset fixture reached {phase}')
                    if phase == 'narration': result(page, 20)
                    else: page.wait_for_function('()=>state?.busy_phase==="interpreting"', timeout=4000)
                    page.locator('#reset-top').click()
                    wait_session(page, old_session)
                    narrator.interpret_release.set(); narrator.narrate_release.set()
                    page.wait_for_timeout(650)
                    check(table.state()['last_roll'] is None and table.state()['pending_check'] is None,
                          f'Reset during {phase} leaves the new adventure untouched')
                    check(page.locator('.roll-event').count() == 0 and page.locator('#die-number').inner_text() == 'Not rolled',
                          f'Late {phase} response cannot restore the old roll')
                    check(len(rolls) == (0 if phase == 'interpretation' else 1), f'Reset during {phase} causes no extra roll')
                page.close()
                check(not report['errors'], 'No browser JavaScript errors')
                report['passed'] = True
            finally:
                narrator.interpret_release.set(); narrator.narrate_release.set()
                browser.close()
    finally:
        narrator.interpret_release.set(); narrator.narrate_release.set()
        server.shutdown(); server.server_close(); thread.join(timeout=2)
        (args.output / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']), 'report': str(args.output / 'report.json')}))


if __name__ == '__main__':
    main()
