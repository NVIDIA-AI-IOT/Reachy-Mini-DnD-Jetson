#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise simultaneous browser tabs, lost responses, and multiplayer resets.

Uses an ephemeral loopback table, deterministic dice and a fake narrator. Never
contacts Hermes, Reachy, or audio services. Install tests/requirements-browser.txt and
Playwright Chromium first; DND_TEST_CHROMIUM may select an existing executable.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chromium', default=os.environ.get('DND_TEST_CHROMIUM'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--conversation-only', action='store_true',
                        help='Check that questions and clarifications preserve an offered roll for 1, 2, and 5 players')
    args = parser.parse_args()
    args.output = args.output or ROOT / 'runtime' / ('conversation-browser-check.json' if args.conversation_only else 'multiplayer-browser-check.json')
    from playwright.sync_api import sync_playwright
    sys.path.insert(0, str(ROOT))
    from app import Table, make_handler

    class Narrator:
        def __init__(self):
            self.release = threading.Event()
            self.release.set()

        def health(self):
            return {'available': True, 'mode': 'hermes', 'name': 'Isolated browser fixture'}

        def narrate(self, context):
            # Keep the response open long enough to confirm the same roll in two
            # tabs and inspect the real animation before narration completes.
            time.sleep(1.6)
            if not self.release.wait(timeout=10):
                raise TimeoutError('Fixture narration was not released.')
            return {'text': context['fallback_text'], 'source': 'scripted'}

        def interpret(self, context):
            if context['message'] == 'What does DC mean?':
                return {'kind': 'reply', 'text': 'DC is the target total your roll needs to reach. Your offered gate check is still ready.', 'source': 'hermes'}
            if context['message'] == 'adaasdasd':
                return {'kind': 'clarify', 'text': 'I did not understand that message. Your offered gate check is still ready.', 'source': 'hermes'}
            return {'kind': 'reply', 'text': 'Each hero has three HP and follows their own path. Choose your next move.', 'source': 'hermes'}

    class FixtureTable(Table):
        speech_status = {'enabled': False, 'available': False, 'error': None}

        def state(self):
            result = super().state()
            result['speech'] = dict(self.speech_status)
            return result

    table = FixtureTable(Narrator(), speech=None)
    requests = []
    confirmed_checks = []

    class Handler(make_handler(table)):
        def do_GET(self):
            if urlparse(self.path).path in ('/api/audio', '/api/audio/outputs'):
                return self.json_reply(200, {'selected': 'reachy', 'outputs': [{'id': 'reachy', 'label': 'Reachy Mini'}],
                                            'available': False, 'volume': None, 'muted': False, 'error': 'Audio disabled for this test.'})
            return super().do_GET()

        def do_POST(self):
            if urlparse(self.path).path in ('/api/audio', '/api/audio/outputs'):
                return self.json_reply(503, {'available': False, 'volume': None, 'error': 'Audio disabled for this test.'})
            requests.append(urlparse(self.path).path)
            return super().do_POST()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{server.server_port}/'
    report = {'passed': False, 'checks': [], 'errors': [], 'games': []}
    started = time.monotonic()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    browser = None
    pages = []

    def check(condition, message):
        assert condition, message
        report['checks'].append(message)

    def idle(page):
        page.wait_for_function('()=>document.querySelector("#waiting").hidden', timeout=10000)

    def settled(page, positions):
        page.wait_for_function('expected=>document.querySelector("#adventure-map").dataset.settled==="true" && JSON.stringify([...document.querySelectorAll(".map-mini")].map(el=>Number(el.dataset.stage)))===JSON.stringify(expected)', arg=positions, timeout=10000)

    def sync(page, revision=None):
        revision = table.state()['revision'] if revision is None else revision
        page.wait_for_function('revision=>state && state.revision>=revision && !requestPending && !state.busy && !die.running', arg=revision, timeout=10000)

    def watch_animation(page):
        # Observe rendered state transitions, not calls to implementation methods.
        page.evaluate('''() => {
          window.rollAnimations = 0;
          let rolling = document.querySelector('#dice-tray').classList.contains('rolling');
          new MutationObserver(() => {
            const current = document.querySelector('#dice-tray').classList.contains('rolling');
            if (current && !rolling) window.rollAnimations++;
            rolling = current;
          }).observe(document.querySelector('#dice-tray'), {attributes: true, attributeFilter: ['class']});
        }''')

    def make_page(viewport):
        page = browser.new_page(viewport=viewport)
        page.on('pageerror', lambda error: report['errors'].append(str(error)))
        def record_confirmation(request):
            if request.method=='POST' and urlparse(request.url).path=='/api/roll':
                confirmed_checks.append(request.post_data_json.get('check_id'))
        page.on('request',record_confirmation)
        page.goto(url)
        page.wait_for_load_state('networkidle')
        watch_animation(page)
        pages.append(page)
        return page

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=args.chromium, args=['--no-sandbox'])
            for count in ((1, 2, 5) if args.conversation_only else (2, 3, 5)):
                names = ['Ada', 'Ben', 'Cleo', 'Dax', 'Eli'][:count]
                table.new({'players': count, 'names': names})
                values = iter([20, 1, 20, 20, 20])
                rolls = []

                def roller():
                    value = next(values)
                    rolls.append(value)
                    return value

                table.game.roller = roller
                left = make_page({'width': 1440, 'height': 1050})
                right = make_page({'width': 390, 'height': 844})
                check(left.locator('#speech-status').is_hidden(), f'{count} players: disabled speech has no failure warning')
                # Two tabs choose a hero for the same player. Only the first wins.
                left.locator('[data-hero-id="fighter"]').click()
                right.locator('[data-hero-id="rogue"]').click()
                idle(left)
                idle(right)
                check(table.state()['players'][0]['hero'] == 'fighter', f'{count} players: stale hero selection cannot replace a chosen class')
                check(right.locator('#error-panel').is_visible(), f'{count} players: stale hero selection explains the conflict')
                for hero in ['wizard', 'rogue', 'fighter', 'wizard'][:count - 1]:
                    left.locator(f'[data-hero-id="{hero}"]').click()
                    idle(left)
                sync(right)
                for page in (left, right):
                    settled(page, [0] * count)
                    check(page.locator('.map-mini').count() == count, f'{count} players: every selected hero has its own miniature')
                # Turn ownership is fixed across both tabs; map tokens and the
                # setup selector cannot transfer an active check to someone else.
                check(left.locator('.acting-as').is_hidden(), f'{count} players: no manual lead selector during play')
                check(left.locator('.map-mini').evaluate_all('(nodes)=>nodes.every(node=>node.disabled)'), f'{count} players: map tokens cannot change whose turn it is')
                # A question or unclear message answers in chat without
                # replacing the already offered plan in either browser tab.
                left.locator('[data-action-id="shield"]').click()
                idle(left)
                sync(right)
                offered=copy.deepcopy(table.state()['pending_check'])
                resources={key:copy.deepcopy(table.state()[key]) for key in
                           ('players','turn','current_player_id','action_count','last_roll')}
                offered_label=left.locator('#check-label').inner_text()
                for text,kind,answer in (
                        ('What does DC mean?','reply','DC is the target total'),
                        ('adaasdasd','clarify','I did not understand that message.')):
                    roll_requests=requests.count('/api/roll')
                    left.locator('#action-text').fill(text)
                    left.locator('#send-button').click()
                    idle(left)
                    sync(right)
                    current=table.state()
                    check(current['pending_check']==offered,
                          f'{count} players: {kind} preserves the exact offered check, owner and action')
                    check({key:current[key] for key in resources}==resources,
                          f'{count} players: {kind} changes no HP, position, resources, turn or dice')
                    check(current['messages'][-1]['kind']==kind,
                          f'{count} players: {kind} is delivered as conversation')
                    check(requests.count('/api/roll')==roll_requests and not rolls,
                          f'{count} players: {kind} cannot request or generate a roll')
                    for page in (left,right):
                        check(page.evaluate('state.pending_check')==offered
                              and page.locator('#pending-check').is_visible()
                              and page.locator('#check-label').inner_text()==offered_label,
                              f'{count} players: {kind} keeps the same plan visible in each tab')
                        check(page.locator('#dice-roll-button').is_enabled()
                              and page.locator('#roll-check-button').is_enabled(),
                              f'{count} players: {kind} leaves explicit confirmation available')
                        check(answer in page.locator('#chat-feed .message.dm').last.inner_text(),
                              f'{count} players: {kind} response appears in chat without consuming the plan')
                        check(page.evaluate('window.rollAnimations')==0 and page.locator('.roll-event').count()==0,
                              f'{count} players: {kind} shows no unsolicited die animation or result')
                # Both tabs then confirm the same preserved check; only one
                # server-side die roll can be accepted despite duplicate clicks.
                for page in (left, right):
                    page.evaluate('window.rollAnimations=0')
                before_requests = requests.count('/api/roll')
                before_confirmations = len(confirmed_checks)
                left.locator('#dice-roll-button').evaluate('(button)=>{button.click();button.click();}')
                right.locator('#dice-roll-button').click()
                for page in (left, right):
                    page.wait_for_function('()=>document.querySelector("#dice-tray").classList.contains("rolling")', timeout=3000)
                for page in (left, right):
                    idle(page)
                    sync(page)
                    settled(page, [1] + [0] * (count - 1))
                    check(page.locator('#die-number').inner_text() == 'D20 result: 20', f'{count} players: both tabs settle on the accepted die value')
                    check(page.evaluate('window.rollAnimations') == 1, f'{count} players: simultaneous confirmation shows one roll animation per tab')
                    check(page.locator('#active-player').input_value() == ('2' if count>1 else '1'), f'{count} players: both tabs agree on the next active hero')
                    check(page.locator('.roll-event').count() == 1, f'{count} players: one dice result appears in each chat')
                check(requests.count('/api/roll') - before_requests == 2 and rolls == [20], f'{count} players: double click and competing tab produce only one accepted roll')
                check(confirmed_checks[before_confirmations:]==[offered['id'],offered['id']],
                      f'{count} players: both explicit confirmations submit the original offered check')
                if args.conversation_only:
                    report['games'].append({'players':count,'accepted_rolls':rolls,'preserved_messages':['reply','clarify']})
                    left.close();right.close();pages.clear()
                    continue
                # Reloading an already completed roll never animates it again.
                right.reload()
                right.wait_for_load_state('networkidle')
                watch_animation(right)
                check(right.locator('#die-number').inner_text() == 'D20 result: 20' and right.evaluate('window.rollAnimations') == 0, f'{count} players: reload restores the die without replaying a roll')
                # Lose only the HTTP response after the server commits a spell.
                left.locator('[data-action-id="cast_spell"]').click()
                idle(left)
                sync(right)

                def lose_response(route):
                    response = route.fetch()
                    response.dispose()
                    route.abort('connectionreset')

                left.route('**/api/roll', lose_response, times=1)
                left.locator('#roll-check-button').click()
                left.wait_for_function('()=>!document.querySelector("#error-panel").hidden', timeout=12000)
                left.locator('#retry-button').click()
                sync(left)
                sync(right)
                for page in (left, right):
                    settled(page, [1] + [0] * (count - 1))
                    check(page.locator('.hero-roster-item[data-player-id="2"] .hero-roster-detail').inner_text()=='HP 2 / 3', f'{count} players: lost response applies damage only to Ben')
                    check(page.locator('.hero-roster-item[aria-current="true"] .hero-roster-detail').inner_text()=='HP 3 / 3', f'{count} players: next hero retains their own full health')
                    check('Still at Gate' in page.locator('#roll-consequence').inner_text(), f'{count} players: both tabs explain that the setback blocks progress')
                    check(page.locator('#stage-label').inner_text() == ('Step 2 of 5' if count == 2 else 'Step 1 of 5'), f'{count} players: location counter follows the next hero’s own position')
                    check(page.locator('.roll-event').count() == 2, f'{count} players: reconnect restores one copy of each roll')
                check(rolls == [20, 1] and table.state()['players'][1]['spells_left'] == 0, f'{count} players: lost response spends Ben’s spell once with no reroll')
                check(table.state()['players'][0]['hp'] == 3 and table.state()['players'][1]['hp'] == 2, f'{count} players: only the failed hero loses HP')
                # A server failure keeps the typed message and enables a safe retry.
                message = 'Can I inspect the courtyard guards?'
                left.route('**/api/message', lambda route: route.fulfill(status=503, content_type='application/json', body=json.dumps({'error': 'Temporary test outage.'})), times=1)
                left.locator('#action-text').fill(message)
                left.locator('#send-button').click()
                idle(left)
                check(left.locator('#action-text').input_value() == message and left.locator('#send-button').is_enabled(), f'{count} players: failed chat preserves text and permits retry')
                left.locator('#send-button').click()
                idle(left)
                check(left.locator('#action-text').input_value() == '' and rolls == [20, 1] and table.state()['turn'] == (1 if count == 2 else 0), f'{count} players: question retry neither rolls nor advances any hero')
                # Verify the UI exposes a dead speech worker without stopping play.
                table.speech_status = {'enabled': True, 'available': False, 'error': 'Test speech worker stopped.'}
                left.wait_for_function('()=>!document.querySelector("#speech-status").hidden', timeout=6000)
                check('continue in chat' in left.locator('#speech-status').inner_text() and left.locator('#action-text').is_enabled(), f'{count} players: voice failure is visible while chat remains usable')
                table.speech_status = {'enabled': False, 'available': False, 'error': None}
                # Both tabs request a reset before the other tab polls. The stale
                # reset must show the new table rather than erasing it a second time.
                sync(right)
                old_session = table.state()['session_id']
                resets = requests.count('/api/new')
                left.locator('#reset-top').evaluate('(button)=>{button.click();button.click();}')
                idle(left)
                new_session = table.state()['session_id']
                right.locator('#reset-top').click()
                idle(right)
                check(new_session != old_session and table.state()['session_id'] == new_session, f'{count} players: competing reset cannot replace the newly created adventure')
                check(requests.count('/api/new') - resets == 2, f'{count} players: duplicate reset click sends one request')
                check(right.locator('#error-panel').is_visible() and right.locator('[data-hero-id="fighter"]').is_enabled(), f'{count} players: stale reset restores usable hero setup with an explanation')
                check(all(member['hp'] == 3 and not member['hero'] for member in table.state()['players']), f'{count} players: reset restores each hero’s HP and selection')
                # A remote reset also updates the observer's editable party roster
                # and discards a draft action that belonged to the previous game.
                replacement_names = ['Dax', 'Eli', 'Faye'] if count == 2 else ['Gale', 'Hana']
                replacement_count = len(replacement_names)
                left.locator('#party-setup > summary').click()
                left.locator('#player-count').select_option(str(replacement_count))
                for index, name in enumerate(replacement_names, 1):
                    left.locator(f'#player-name-{index}').fill(name)
                right.locator('#action-text').evaluate('(input)=>{input.value="Old adventure draft"}')
                left.locator('#new-adventure').click()
                idle(left)
                right.wait_for_function('count=>document.querySelectorAll("#active-player option").length===count', arg=replacement_count, timeout=7000)
                check(right.locator('#player-count').input_value() == str(replacement_count), f'{count} players: remote new party updates observer player count')
                check(right.locator('#name-fields input').evaluate_all('(inputs)=>inputs.map(input=>input.value)') == replacement_names, f'{count} players: remote new party updates observer names')
                check(right.locator('#action-text').input_value() == '', f'{count} players: remote reset clears the previous adventure’s draft')
                for page in (left, right):
                    check(not page.evaluate('()=>document.documentElement.scrollWidth>innerWidth+1'), f'{count} players: multiplayer UI fits desktop and mobile width')
                # A delayed old GET cannot restore a retired adventure after a
                # newer request has already accepted the replacement session.
                old_snapshot = table.state()
                held = []
                right.route('**/api/state', lambda route: held.append(route), times=1)
                right.evaluate('void refreshState()')
                right.wait_for_timeout(80)
                check(len(held) == 1, f'{count} players: old state response is held in flight')
                latest = table.new({'players': count, 'names': names})
                right.evaluate('void refreshState()')
                right.wait_for_function('session=>state.session_id===session', arg=latest['session_id'], timeout=6000)
                held[0].fulfill(status=200, content_type='application/json', body=json.dumps(old_snapshot))
                right.wait_for_timeout(120)
                check(right.evaluate('state.session_id') == latest['session_id'], f'{count} players: delayed old GET cannot revive the retired adventure')
                # Reset from the second tab while the first tab is awaiting
                # narration. The old response must not resurrect its roll or map.
                table.new({'players': count, 'names': names, 'heroes': ['fighter', 'wizard', 'rogue', 'fighter', 'wizard'][:count]})
                table.game.roller = lambda: 20
                for page in (left, right):
                    page.reload()
                    page.wait_for_load_state('networkidle')
                left.locator('[data-action-id="shield"]').click()
                idle(left)
                sync(right)
                table.narrator.release.clear()
                left.locator('#dice-roll-button').click()
                right.evaluate('void refreshState()')
                right.wait_for_function('()=>state.busy && state.last_roll && !die.running', timeout=6500)
                rolling_session = table.state()['session_id']
                right.locator('#reset-top').click()
                idle(right)
                reset_session = table.state()['session_id']
                check(reset_session != rolling_session, f'{count} players: reset interrupts an in-flight narration')
                table.narrator.release.set()
                left.wait_for_function('session=>state.session_id===session && !requestPending && !die.running', arg=reset_session, timeout=6000)
                for page in (left, right):
                    check(page.locator('.roll-event').count() == 0 and page.locator('.map-mini').count() == 0, f'{count} players: late old narration cannot restore dice history or hero positions')
                    check(page.locator('#die-number').inner_text() == 'Not rolled' and all(value=='HP 3 / 3' for value in page.locator('.hero-roster-detail').all_inner_texts()), f'{count} players: reset leaves both tabs with a clean die and full HP')
                report['games'].append({'players': count, 'accepted_rolls': rolls, 'hp_before_reset': 2, 'remote_party_size': replacement_count})
                left.close()
                right.close()
                pages.clear()
            check(not report['errors'], 'No browser JavaScript errors')
            report['passed'] = True
            browser.close()
            browser = None
    except Exception as error:
        report['failure'] = str(error)
        for index, page in enumerate(pages):
            try:
                page.screenshot(path=str(args.output.parent / f'multiplayer-failure-{index}.png'), full_page=True)
            except Exception:
                pass
        raise
    finally:
        table.narrator.release.set()
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        report['elapsed_seconds'] = round(time.monotonic() - started, 2)
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps({key: len(value) if key == 'checks' else value for key, value in report.items() if key != 'errors'}))


if __name__ == '__main__':
    main()
