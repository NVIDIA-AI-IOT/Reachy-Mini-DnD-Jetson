#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise the real drawer and installed native Hermes UI against inert fixtures.

No model, TTS, robot, live game, OpenShell gateway, or policy probe is invoked.
Log states are mocked presentation data, not live enforcement evidence.
Requires Playwright; DND_TEST_CHROMIUM can select an installed Chromium binary.
"""
from __future__ import annotations

import argparse
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
import re
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import Table, make_handler
from engine import Encounter
from hermes.dashboard import HermesDashboard
from hermes.game_skills import SKILL_NAMES, read_skill
from playwright.sync_api import sync_playwright

TITLES = ['Adi · Gate · interpret · browser fixture', 'Mira · Bridge · interpret · browser fixture']
IDS = ['dnd-' + 'a' * 32, 'dnd-' + 'b' * 32]
GAME_SKILLS = SKILL_NAMES
REQUEST = '{"message":"Can I examine the gate?","actor":{"name":"Adi"},"stage_index":0}'
RESPONSE = '{"kind":"reply","text":"The gate bears a silver rune."}'
XSS = '<img src=x onerror="window.observerInjected=true"> <script>window.observerInjected=true</script> [unsafe](javascript:alert(1))'
LOG = ('[1790877600.118] [sandbox] [OCSF ] [ocsf] HTTP:GET [MED] DENIED GET '
       'http://host.openshell.internal:8792/__openshell_demo__/robot-control/' + 'c' * 32
       + ' [policy:dungeon_master_bridge]')


class InertNarrator:
    def health(self):
        return {'available': True, 'mode': 'hermes', 'name': 'Nemotron 3.5 Bolt E4B Q4_K_M'}

    def interpret(self, context):
        raise AssertionError('The observer must not invoke a model.')

    def narrate(self, context):
        raise AssertionError('The observer must not invoke a model.')


class InertAudio:
    @staticmethod
    def get_outputs():
        return {'selected': 'reachy', 'outputs': [{'id': 'reachy', 'label': 'Reachy Mini'}],
                'muted': False, **InertAudio.get_state()}

    @staticmethod
    def select_output(value):
        raise AssertionError('Hardware speaker selection is disabled in this fixture.')

    @staticmethod
    def get_state():
        return {'available': False, 'volume': None, 'error': 'Audio disabled for the observer check.'}

    @staticmethod
    def set_volume(*args, **kwargs):
        raise AssertionError('The observer must not change volume.')


def seed_history(path):
    with sqlite3.connect(path) as db:
        db.executescript('''
            CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, model TEXT, title TEXT,
              started_at REAL, ended_at REAL, message_count INTEGER, tool_call_count INTEGER,
              input_tokens INTEGER, output_tokens INTEGER);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,
              content TEXT, timestamp REAL);
        ''')
        for number, ident in enumerate(IDS):
            db.execute('INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (ident, 'cli', 'nemotron-3.5-bolt-e4b-q4km', TITLES[number], time.time() - 10 + number,
                        time.time() - 5, 2, 0, 25, 18))
            contents = (REQUEST, RESPONSE) if number == 0 else (XSS, '{"kind":"clarify","text":"What would you like to try?"}')
            for role, content in zip(('user', 'assistant'), contents):
                db.execute('INSERT INTO messages(session_id,role,content,timestamp) VALUES (?,?,?,?)',
                           (ident, role, content, time.time() - 5))
        db.execute('INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)',
                   ('personal-secret', 'telegram', 'private-model', 'DO NOT DISPLAY PERSONAL SESSION',
                    time.time(), None, 1, 0, 1, 1))
        db.execute('INSERT INTO messages(session_id,role,content,timestamp) VALUES (?,?,?,?)',
                   (IDS[0], 'system', 'DO NOT DISPLAY SYSTEM PROMPT', time.time()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--require-native', action='store_true', help='Require the installed original Hermes bundle')
    args = parser.parse_args()
    native_available = False
    runtime = ROOT / 'runtime'
    runtime.mkdir(exist_ok=True)
    report = {'passed': False, 'fixture_only': True,
              'notice': 'Isolated browser fixtures; native Hermes frontend, mocked log states. Not live OpenShell enforcement.',
              'checks': [], 'skipped': [], 'page_errors': [], 'failed_assets': [],
              'failed_dashboard_apis': [], 'screenshots': []}
    fixture = {'status': 'inactive', 'lines': [], 'message': 'OpenShell is not enabled for this fixture.', 'reads': 0}
    skill_sources = {name: read_skill(name) for name in GAME_SKILLS}
    table = Table(InertNarrator())
    table.game = Encounter(2, names=['Adi', 'Mira'], heroes=['fighter', 'wizard'])

    def check(condition, label):
        assert condition, label
        report['checks'].append(label)

    def mechanics():
        state = table.state()
        state.pop('elapsed_seconds', None)
        return state

    def logs():
        fixture['reads'] += 1
        return {'mode': 'native' if fixture['status'] == 'inactive' else 'openshell',
                'status': fixture['status'], 'message': fixture['message'],
                'lines': fixture['lines'], 'captured_at': time.time() if fixture['status'] == 'available' else None}

    def close_drawer(page, method='button'):
        if method == 'frame_escape':
            frame = page.frame_locator('#observer-hermes-frame')
            frame.locator('body').click(position={'x': 5, 'y': 5})
            page.keyboard.press('Escape')
        elif method == 'escape':
            page.locator('#observer-close').focus()
            page.keyboard.press('Escape')
        else:
            page.locator('#observer-close').click()
        page.wait_for_function('()=>!document.querySelector("#observer-drawer").open')
        page.wait_for_function('()=>document.activeElement.id === "observer-open"')
        check(page.locator('#observer-hermes-frame').get_attribute('src') is None, 'Closing unloads the native Hermes frame')
        check(page.locator('#observer-hermes-frame').is_hidden(), 'Closed drawer hides its frame')

    def open_drawer(page):
        page.locator('#observer-open').click()
        page.wait_for_function('()=>document.querySelector("#observer-drawer").open')
        page.locator('#observer-hermes-tab').click()
        if native_available:
            page.frame_locator('#observer-hermes-frame').get_by_text(TITLES[0], exact=True).wait_for(timeout=15000)
        else:
            page.locator('#observer-hermes-message').wait_for(state='visible')
            page.wait_for_function('(expected)=>document.querySelector("#observer-hermes-message").textContent === expected',
                                   arg=dashboard.status()['message'])
        return page.frame_locator('#observer-hermes-frame')

    def screenshot(page, label):
        page.evaluate("""() => {
            const banner = document.createElement('div'); banner.id = 'observer-fixture-banner';
            banner.textContent = 'ISOLATED UI CHECK · sample history and mocked logs · not live enforcement';
            Object.assign(banner.style, {position:'fixed', top:'0', left:'0', right:'0', zIndex:'99999',
              color:'white', background:'#673826', font:'11px sans-serif', textAlign:'center',
              padding:'4px', pointerEvents:'none'});
            document.querySelector('#observer-drawer').prepend(banner);
        }""")
        path = runtime / ('observer-' + label + '.png')
        page.screenshot(path=str(path), full_page=True)
        report['screenshots'].append(str(path))
        page.locator('#observer-fixture-banner').evaluate('(node)=>node.remove()')

    temporary = tempfile.TemporaryDirectory(prefix='reachy-observer-browser-')
    server = thread = browser = None
    try:
        db = Path(temporary.name) / 'state.db'
        seed_history(db)
        original_db = hashlib.sha256(db.read_bytes()).hexdigest()
        dashboard = HermesDashboard(
            Path(os.environ.get('DND_HERMES_DIR', '/home/jetson/.hermes/hermes-agent')),
            db, model_id='nemotron-3.5-bolt-e4b-q4km')
        native_available = dashboard.status()['available']
        report['native_bundle_available'] = native_available
        if args.require_native:
            check(native_available, 'Installed original Hermes web bundle is available')
        if not native_available:
            report['skipped'].append('Native Hermes history, Skills rendering, native assets and inside-frame Escape require an installed original Hermes bundle.')

        class Handler(make_handler(table, InertAudio(), dashboard=dashboard, observer_reader=logs)):
            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        before = mechanics()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=os.environ.get('DND_TEST_CHROMIUM'), args=['--no-sandbox'])
            for viewport in ({'width': 1440, 'height': 1050}, {'width': 390, 'height': 844}):
                fixture.update(status='inactive', lines=[], message='OpenShell is not enabled for this fixture.')
                page = browser.new_page(viewport=viewport, reduced_motion='reduce')
                page.on('pageerror', lambda error: report['page_errors'].append(str(error)))
                requests = []
                assets = []
                page.on('request', lambda request: requests.append((request.method, request.url)))

                def response_seen(response):
                    if '/hermes/api/' in response.url and response.status >= 400:
                        # UI navigation must request only supported reads. The
                        # explicit denied-API checks use a separate context below.
                        report['failed_dashboard_apis'].append(
                            {'url': response.url, 'status': response.status})
                    if '/hermes/assets/' in response.url or '/hermes/fonts' in response.url:
                        assets.append(response.url)
                        if response.status >= 400:
                            report['failed_assets'].append({'url': response.url, 'status': response.status})

                page.on('response', response_seen)
                page.goto(base + '/')
                page.wait_for_load_state('networkidle')
                check(page.locator('#observer-drawer').is_hidden(), 'Drawer starts closed')
                check(page.locator('#observer-hermes-frame').get_attribute('src') is None, 'Closed page loads no Hermes iframe')
                check(not any('/api/observer' in url or '/hermes/' in url for _, url in requests), 'Closed page makes no observer or dashboard requests')
                frame = open_drawer(page)
                page.wait_for_load_state('networkidle')
                rectangle = page.locator('#observer-drawer').bounding_box()
                ratio = .75 if viewport['width'] > 800 else 1
                check(abs(rectangle['width'] - viewport['width'] * ratio) <= 2, f"Drawer width is {int(ratio*100)}% at {viewport['width']}px")
                check(abs(rectangle['x'] + rectangle['width'] - viewport['width']) <= 2, 'Drawer is anchored to the right edge')
                check(abs(rectangle['height'] - viewport['height']) <= 2, 'Drawer covers the viewport height')
                check('Not enabled' in page.locator('#observer-policy-status').inner_text(), 'Native mode clearly reports Not enabled')
                check(page.locator('#observer-policy-lines').is_hidden(), 'Inactive state displays no sample denial as live evidence')
                if native_available:
                    actual_frame = page.locator('#observer-hermes-frame').element_handle().content_frame()
                    check(actual_frame.evaluate('()=>window.__HERMES_GAME_VIEWER__') is True,
                          'Native Hermes uses the read-only game viewer mode')
                    check(frame.get_by_role('heading', name='Sessions', exact=True).is_visible(),
                          'Original Hermes Sessions view is loaded')

                    def readonly_navigation():
                        links = frame.locator('nav a').evaluate_all(
                            '(nodes)=>nodes.map(node=>node.getAttribute("href"))')
                        check(set(links) == {'/hermes/sessions', '/hermes/models', '/hermes/logs', '/hermes/skills'},
                              'Native navigation contains only Sessions, Models, Logs and Skills')
                        content = frame.locator('body').inner_text()
                        check('Gateway Status' not in content and 'Restart Gateway' not in content,
                              'Game viewer does not show unrelated gateway status or restart controls')
                        check('Session token unavailable' not in content,
                              'Game viewer does not show the disconnected dashboard chat')
                        check(not frame.get_by_role('button', name=re.compile(
                            r'^(New chat|Restart Gateway|Update Hermes|Switch profile|Manage profiles)$', re.I)).count(),
                              'Game viewer has no chat, gateway or profile management controls')

                    readonly_navigation()
                    check(not frame.get_by_role('button', name=re.compile(
                        r'(prune|import|delete|rename|resume|save title|select session|select all)', re.I)).count(),
                          'Sessions expose history without mutation, selection or resume controls')
                    check(bool(assets), 'Native Hermes JavaScript/CSS/font assets loaded')
                    check('DO NOT DISPLAY PERSONAL SESSION' not in frame.locator('body').inner_text(), 'Viewer excludes personal Hermes sessions')
                    frame.get_by_text(TITLES[0], exact=True).click()
                    frame.get_by_text(REQUEST, exact=True).wait_for(timeout=5000)
                    check(RESPONSE in frame.locator('body').inner_text(), 'Original Hermes message rendering shows actual request and structured reply')
                    check('DO NOT DISPLAY SYSTEM PROMPT' not in frame.locator('body').inner_text(), 'Viewer excludes hidden system prompts')
                    screenshot(page, f"native-{viewport['width']}")
                    frame.get_by_text(TITLES[1], exact=True).click()
                    frame.get_by_text('<img src=x', exact=False).wait_for(timeout=5000)
                    check(frame.locator('img[src="x"], script:not([src])').count() == 0, 'Native transcript does not create injected image or script elements')
                    check(frame.locator('a[href^="javascript:"]').count() == 0, 'Native transcript rejects javascript links')
                    actual_frame = page.locator('#observer-hermes-frame').element_handle().content_frame()
                    check(actual_frame.evaluate('()=>window.observerInjected') is None, 'Native transcript cannot execute the fixture payload')
                    # Exercise every supported native route at both widths.
                    # Direct navigation also covers collapsed mobile sidebars.
                    actual_frame.goto(base + '/hermes/models')
                    frame.get_by_text('Game model', exact=True).wait_for(timeout=15000)
                    frame.get_by_text('nemotron-3.5-bolt-e4b-q4km', exact=True).first.wait_for(timeout=15000)
                    actual_frame.wait_for_function(
                        '()=>document.body.textContent.includes("Local llama.cpp")', timeout=15000)
                    page.wait_for_load_state('networkidle')
                    model_text = frame.locator('body').inner_text()
                    check('nemotron-3.5-bolt-e4b-q4km' in model_text and 'Local llama.cpp' in model_text,
                          'Models shows the configured local game model and provider')
                    check('(unset)' not in model_text and 'private-model' not in model_text,
                          'Models excludes unset placeholders and personal models')
                    # The worker does not persist measured token usage. Only
                    # scoped request counts are meaningful in this viewer.
                    check(frame.get_by_text('1', exact=True).count() >= 1
                          and frame.get_by_text('2', exact=True).count() >= 1,
                          'Models renders one game model and two scoped game requests')
                    check(not frame.get_by_role('button', name=re.compile(
                        r'^(Change|Configure|Use as)(\b|$)', re.I)).count(),
                          'Models exposes no configuration or assignment controls')
                    check(not frame.locator('a[href="/config"], a[href="/hermes/config"]').count(),
                          'Models does not link to unavailable administrative configuration')
                    readonly_navigation()
                    screenshot(page, f"models-{viewport['width']}")

                    actual_frame.goto(base + '/hermes/logs')
                    frame.get_by_text('Game request log', exact=True).wait_for(timeout=15000)
                    frame.get_by_text(IDS[0], exact=False).first.wait_for(timeout=15000)
                    log_text = frame.locator('body').inner_text()
                    check(all(ident in log_text for ident in IDS),
                          'Logs show both actual scoped game request identifiers')
                    check(all(label in log_text for label in ('Adi', 'Gate', 'Mira', 'Bridge', 'interpret')),
                          'Logs show the recorded players, locations and request type')
                    check('nemotron-3.5-bolt-e4b-q4km' in log_text,
                          'Logs identify the model that handled the recorded requests')
                    check(all(secret not in log_text for secret in (
                        'personal-secret', 'private-model', 'DO NOT DISPLAY PERSONAL SESSION',
                        'DO NOT DISPLAY SYSTEM PROMPT', REQUEST, RESPONSE, XSS)),
                          'Logs contain request metadata without personal sessions or prompt content')
                    check(not frame.get_by_role('button', name=re.compile(
                        r'^(gateway|errors|tools|cli|cron)$', re.I)).count(),
                          'Logs cannot switch to host gateway, tools or other log files')
                    check(frame.locator('#logs-auto-refresh').count() == 1,
                          'Native request log keeps its supported auto-refresh control')
                    readonly_navigation()
                    screenshot(page, f"logs-{viewport['width']}")

                    actual_frame.goto(base + '/hermes/skills')
                    enabled_label = f'{len(GAME_SKILLS)}/{len(GAME_SKILLS)} enabled'
                    frame.get_by_text(enabled_label, exact=True).wait_for(timeout=15000)
                    check(frame.get_by_text(enabled_label, exact=True).is_visible(),
                          'Original Hermes Skills page lists every enabled gameplay skill')
                    for name, expected_content in skill_sources.items():
                        frame.get_by_text(name, exact=True).wait_for(timeout=5000)
                        frame.get_by_role('button', name='View ' + name, exact=True).click()
                        frame.locator('#skill-editor-content').wait_for(timeout=5000)
                        actual_frame.wait_for_function(
                            '(expected) => document.querySelector("#skill-editor-content")?.value === expected',
                            arg=expected_content, timeout=5000)
                        check(frame.locator('#skill-editor-content').input_value() == expected_content,
                              'Native skill content matches the authored document: ' + name)
                        check(frame.locator('#skill-editor-content').evaluate('(node)=>node.readOnly'),
                              'Native skill content is read-only: ' + name)
                        check(not frame.get_by_role('button', name=re.compile(r'^Save', re.I)).count(),
                              'Native skill viewer offers no save operation: ' + name)
                        frame.get_by_role('button', name='Close', exact=True).first.click()
                    check(not frame.get_by_role('button', name=re.compile(
                        r'(Learn a skill|New skill|Browse hub|^Edit |^Delete |^Enable |^Disable )', re.I)).count(),
                          'Skills expose authored documents without install, edit or enable controls')
                    check(frame.get_by_role('switch').evaluate_all(
                        '(nodes)=>nodes.every(node=>node.disabled || node.getAttribute("aria-disabled") === "true")'),
                          'Skills has no enabled toggle that could change agent behavior')
                    readonly_navigation()
                    screenshot(page, f"skills-{viewport['width']}")
                    for unsupported in ('chat', 'config', 'docs'):
                        actual_frame.goto(base + '/hermes/' + unsupported)
                        frame.get_by_text(TITLES[0], exact=True).wait_for(timeout=15000)
                        actual_frame.wait_for_url(base + '/hermes/sessions')
                        check('Session token unavailable' not in frame.locator('body').inner_text(),
                              'Unsupported deep link redirects to readable sessions: ' + unsupported)
                    check(not report['failed_dashboard_apis'],
                          'Every visible native page loads without a denied or failing API read')
                    close_drawer(page, 'frame_escape')
                else:
                    check(page.locator('#observer-hermes-frame').is_hidden(), 'Missing native bundle does not show an empty or imitation dashboard')
                    check('hermes/scripts/build-dashboard.sh' in page.locator('#observer-hermes-message').inner_text(),
                          'Missing native bundle explains how to build the dashboard')
                    screenshot(page, f"missing-bundle-{viewport['width']}")
                    close_drawer(page, 'escape')
                # Check both wrapper and native iframe polling stop across an interval.
                page.wait_for_timeout(200)
                request_count = sum('/api/observer' in url or '/hermes/' in url for _, url in requests)
                page.wait_for_timeout(5500)
                check(request_count == sum('/api/observer' in url or '/hermes/' in url for _, url in requests), 'Closing stops both wrapper and native dashboard polling')
                frame = open_drawer(page)
                page.locator('#observer-policy-tab').click()
                fixture.update(status='unavailable', message='The log collector is unavailable.', lines=[LOG])
                page.locator('#observer-refresh').click()
                page.wait_for_function('()=>document.querySelector("#observer-policy-status").textContent === "Evidence unavailable"')
                check(page.locator('#observer-policy-lines').is_hidden(), 'Unavailable feed hides stale or unverified lines')
                fixture.update(status='available', message='Mocked native log excerpt for this UI check.', lines=[LOG, XSS])
                page.locator('#observer-refresh').click()
                page.wait_for_function('()=>document.querySelector("#observer-policy-status").textContent === "Live evidence"')
                page.locator('#policy-raw > summary').click()
                check(LOG in page.locator('#observer-policy-lines').inner_text(), 'Connected fixture renders the native policy line and probe identifier')
                check(XSS in page.locator('#observer-policy-lines').inner_text(), 'Log content is rendered literally')
                check(page.locator('#observer-policy img, #observer-policy script').count() == 0, 'Log content cannot insert HTML or scripts')
                check(page.evaluate('()=>window.observerInjected') is None, 'Log content cannot execute event handlers')
                check(page.locator('#observer-policy-time').is_visible(), 'Available log feed includes its capture time')
                check(not page.evaluate('()=>document.documentElement.scrollWidth > innerWidth + 1'), 'Expanded log viewer causes no page overflow')
                screenshot(page, f"mocked-logs-{'native' if native_available else 'missing'}-{viewport['width']}")
                page.locator('#policy-raw > summary').click()
                check(page.locator('#observer-policy-lines').is_hidden(), 'Policy logs can be collapsed without closing Hermes')
                close_drawer(page)
                open_drawer(page)
                close_drawer(page, 'escape')
                check(mechanics() == before, 'Opening, inspecting, refreshing and closing change no gameplay state')
                check(not any(method != 'GET' for method, _ in requests), 'Observer interaction sends no mutation request')
                page.close()

            request = browser.new_context().request
            # Hidden administrative operations remain denied at the API boundary.
            for path in ('/hermes/api/config', '/hermes/api/env', '/hermes/api/keys',
                         '/hermes/api/terminal', '/hermes/api/gateway/restart',
                         '/hermes/api/skills?profile=personal',
                         '/hermes/api/skills/hub/search',
                         '/hermes/api/tools/toolsets/terminal/config',
                         '/hermes/api/sessions/personal-secret/messages',
                         '/hermes/api/sessions/' + IDS[0] + '/messages?profile=personal'):
                response = request.get(base + path)
                check(response.status == 403, f'Viewer rejects protected GET {path}')
            for method in ('POST', 'PUT', 'PATCH', 'DELETE'):
                for path in ('/api/observer', '/hermes/api/sessions/' + IDS[0], '/hermes/api/config', '/hermes/api/terminal',
                             '/hermes/api/skills', '/hermes/api/skills/toggle', '/hermes/api/skills/content'):
                    response = request.fetch(base + path, method=method, data={'title': 'unauthorized change'})
                    check(response.status in (403, 405, 501), f'Viewer rejects {method} {path}')
            check(hashlib.sha256(db.read_bytes()).hexdigest() == original_db, 'Viewer and denied mutations never modify the session database')
            check(mechanics() == before, 'Denied observer API attempts leave the adventure unchanged')
            check(all(read_skill(name) == content for name, content in skill_sources.items()),
                  'Skill inspection and denied mutations never change authored skill documents')
            check(not report['failed_assets'], 'All requested native dashboard assets returned successfully')
            check(not report['failed_dashboard_apis'], 'No dashboard API failures during supported navigation')
            check(not report['page_errors'], 'No browser JavaScript errors')
            report['passed'] = True
            browser.close()
            browser = None
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass  # Playwright may already have closed after a failed check.
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
        temporary.cleanup()
        rendered_report = json.dumps(report, indent=2)
        (runtime / 'observer-browser-check.json').write_text(rendered_report)
        variant = 'native' if native_available else 'missing-bundle'
        (runtime / f'observer-browser-{variant}-check.json').write_text(rendered_report)
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']),
                      'page_errors': report['page_errors'], 'failed_assets': report['failed_assets'],
                      'failed_dashboard_apis': report['failed_dashboard_apis'], 'skipped': report['skipped'],
                      'notice': report['notice']}))


if __name__ == '__main__':
    main()
