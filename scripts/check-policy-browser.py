#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Isolated OpenShell presentation fixtures; never a live enforcement test."""
from pathlib import Path
import json
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import Table, make_handler
from playwright.sync_api import sync_playwright


class Narrator:
    def health(self):
        return {'available': True, 'mode': 'hermes', 'name': 'Browser fixture'}

    def interpret(self, context):
        raise AssertionError('No model requests in the observer')


class Dashboard:
    def status(self):
        return {'available': True, 'mode': 'readonly'}


class Audio:
    def get_state(self):
        return {'available': False, 'volume': None}

    def get_outputs(self):
        return {'outputs': [], 'selected': 'reachy', 'available': False}


def main():
    output = ROOT / 'runtime/policy-browser-check'
    output.mkdir(parents=True, exist_ok=True)
    fixture = {'status': 'available', 'policy_status': 'available', 'denial': False, 'probe_status': 'blocked', 'calls': 0, 'event_count': 1, 'observed_at': time.time()}
    probe_id = 'd' * 32
    probe_path = '/__openshell_demo__/robot-control/' + probe_id
    xss = '<img src=x onerror="window.policyInjected=true">'
    policy = {'status': 'available', 'checked_at': time.time(), 'fingerprint': 'a' * 64,
              'name': 'dungeon_master_bridge', 'endpoint': 'host.openshell.internal:8792',
              'allowed': [{'method': method, 'path': path} for method, path in [
                  ('POST', '/v1/chat/completions'), ('POST', '/speech/say'), ('POST', '/audio'), ('GET', '/v1/models')]],
              'filesystem': {'read_only': ['/app', '/opt/hermes'], 'read_write': ['/app/runtime', '/tmp'], 'landlock': 'hard_requirement'},
              'process': {'user': 'sandbox', 'group': 'sandbox'}, 'default_deny': True}

    def snapshot():
        events = [{'timestamp': fixture['observed_at'] - 60 + index, 'method': 'POST', 'path': '/v1/chat/completions',
                   'action': 'ALLOWED', 'policy': 'dungeon_master_bridge', 'kind': 'model'}
                  for index in range(fixture['event_count'])]
        if fixture['denial']:
            events.append({'timestamp': time.time() - 2, 'method': 'GET', 'path': probe_path,
                           'action': 'DENIED', 'policy': 'dungeon_master_bridge', 'kind': 'probe'})
        return {'mode': 'openshell', 'status': fixture['status'], 'message': 'ISOLATED UI FIXTURE — not live enforcement',
                'captured_at': time.time(), 'policy': {**policy, 'status': fixture['policy_status']}, 'events': events,
                'activity': {'window_seconds': 600, 'health_checks': 42, 'observed_since': time.time() - 120},
                'lines': [xss, 'Fixture native evidence: GET ' + probe_path]}

    class TestTable(Table):
        def policy_probe(self, body):
            assert body == {}
            fixture['calls'] += 1
            time.sleep(.3)
            fixture['denial'] = fixture['probe_status'] == 'blocked'
            return {'probe': {'status': fixture['probe_status'], 'probe_id': probe_id,
                             'http_status': 403, 'reason': 'Generic 403 is not verified policy evidence.', 'synthetic': True}}

    table = TestTable(Narrator())
    initial = table.game.public()

    class Handler(make_handler(table, Audio(), dashboard=Dashboard(), observer_reader=snapshot)):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == '/hermes/sessions':
                body = b'<!doctype html><html><body>Hermes fixture history</body></html>'
                self.send_response(200); self.send_header('Content-Type', 'text/html')
                self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
            else:
                super().do_GET()

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    report = {'fixture_only': True, 'passed': False, 'checks': [], 'errors': [], 'screenshots': []}

    def check(value, label):
        assert value, label
        report['checks'].append(label)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=os.environ.get('DND_TEST_CHROMIUM'), args=['--no-sandbox', '--disable-dev-shm-usage'])
            try:
                for width, height in [(1440, 1100), (390, 844)]:
                    fixture.update(status='available', policy_status='available', denial=False, probe_status='blocked', event_count=1)
                    page = browser.new_page(viewport={'width': width, 'height': height}, reduced_motion='reduce')
                    page.on('pageerror', lambda e: report['errors'].append(str(e)))
                    posts = []; page.on('request', lambda r: posts.append(r.url) if r.method == 'POST' else None)
                    page.goto(f'http://127.0.0.1:{server.server_port}/'); page.wait_for_load_state('networkidle')
                    page.locator('#observer-open').click()
                    page.locator('#policy-configured').wait_for(state='visible')
                    check(page.locator('#observer-hermes-frame').get_attribute('src') is None, 'Policy-first view does not load Hermes iframe')
                    check(page.locator('#policy-capabilities li').count() == 4, 'Capabilities reflect supplied rules')
                    capabilities = page.locator('#policy-capabilities').inner_text()
                    check('Speech (queue)' in capabilities and 'cancel' not in capabilities, 'Speech summary reflects queue-only permission')
                    check('Speaker settings (change)' in capabilities and 'read' not in capabilities, 'Speaker summary reflects write-only permission')
                    check('Status (model)' in capabilities and 'speech status' not in capabilities, 'Status summary reflects only present routes')
                    check(not page.locator('#policy-details').evaluate('(el)=>el.open') and
                          not page.locator('#policy-raw').evaluate('(el)=>el.open'), 'Policy and raw evidence start collapsed')
                    page.locator('#policy-details > summary').click()
                    check(json.loads(page.locator('#policy-rules').inner_text()) == policy,
                          'Expanded policy shows the actual supplied rules and filesystem limits')
                    page.locator('#policy-details > summary').click()
                    # Refresh with genuinely different permissions: old capability prose must disappear.
                    original_rules = policy['allowed']
                    policy['allowed'] = [{'method': 'GET', 'path': '/audio/outputs'}, {'method': 'GET', 'path': '/health'}]
                    page.locator('#observer-refresh').click()
                    page.wait_for_function('()=>document.querySelectorAll("#policy-capabilities li").length === 2')
                    capabilities = page.locator('#policy-capabilities').inner_text()
                    check('Speaker settings (read)' in capabilities and 'change' not in capabilities and 'Speech' not in capabilities,
                          'Changed policy removes absent permissions and updates remaining scopes')
                    check(json.loads(page.locator('#policy-rules').text_content())['allowed'] == policy['allowed'],
                          'Exact policy details refresh with capability summary')
                    policy['allowed'] = original_rules
                    fixture['event_count'] = 8
                    page.locator('#observer-refresh').click()
                    page.wait_for_function('()=>document.querySelectorAll(".policy-event").length === 6')
                    times = page.locator('.policy-event time').evaluate_all('(nodes)=>nodes.map(node=>Date.parse(node.dateTime))')
                    check(times == sorted(times, reverse=True) and
                          abs(times[-1] / 1000 - (fixture['observed_at'] - 58)) < .01,
                          'Compact activity shows only the six newest actual requests')
                    check(page.locator('.policy-event details[open]').count() == 0, 'Request evidence is collapsed by default')
                    fixture['event_count'] = 1
                    page.locator('#observer-refresh').click()
                    page.wait_for_function('()=>document.querySelectorAll(".policy-event").length === 1')
                    check('42' in page.locator('#policy-routine').inner_text(), 'Routine health checks grouped separately')
                    check(page.locator('.policy-event[data-denied="true"]').count() == 0, 'No blocked event is invented before the test')
                    page.locator('#policy-probe').click()
                    check(page.locator('#policy-probe').is_disabled(), 'Probe prevents duplicate submission while running')
                    page.get_by_text('HTTP 403. Confirmed in the log.', exact=True).wait_for()
                    check(page.locator('.policy-event[data-denied="true"]').count() == 1, 'A correlated denial is shown')
                    denied = page.locator('.policy-event[data-denied="true"]')
                    check('Policy test' in denied.inner_text(), 'Synthetic event is labelled as a policy test')
                    denied.locator('summary').click()
                    check('Read-only test; no robot command.' in denied.inner_text() and probe_path in denied.inner_text(),
                          'Expanded test evidence identifies its synthetic path and limited effect')
                    denied.locator('summary').click()
                    check(posts and all(u.endswith('/api/observer/probe') for u in posts), 'Only explicit fixed probe is posted')
                    page.locator('#policy-raw > summary').click()
                    check(xss in page.locator('#observer-policy-lines').inner_text(), 'Raw log text is literal')
                    check(page.locator('#observer-policy img').count() == 0 and page.evaluate('window.policyInjected') is None, 'Evidence does not execute HTML')
                    page.locator('#policy-raw > summary').click()
                    page.locator('#observer-policy').evaluate('(el)=>el.scrollTop=0')
                    # Screenshot is visibly labelled; it cannot be mistaken for live enforcement.
                    page.locator('#observer-mode').evaluate('(el)=>el.textContent="· Isolated UI fixture"')
                    shot = output / f'policy-{width}.png'; page.screenshot(path=str(shot)); report['screenshots'].append(str(shot))
                    check(page.locator('#observer-drawer').evaluate('(el)=>el.scrollWidth <= el.clientWidth+1'), f'Drawer fits {width}px')
                    check(page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'), 'No page overflow')
                    page.locator('#observer-policy-tab').focus(); page.keyboard.press('ArrowRight')
                    page.frame_locator('#observer-hermes-frame').get_by_text('Hermes fixture history').wait_for()
                    check(page.locator('#observer-hermes-tab').get_attribute('aria-selected') == 'true', 'Keyboard switches to Hermes history')
                    page.locator('#observer-policy-tab').click()
                    check(page.locator('#observer-hermes-frame').get_attribute('src') is None, 'Leaving Hermes unloads its polling iframe')
                    fixture.update(status='unavailable')
                    page.locator('#observer-refresh').click()
                    page.get_by_text('Evidence unavailable', exact=True).wait_for()
                    check(page.locator('.policy-event').count() == 0 and page.locator('#observer-policy-lines').is_hidden(),
                          'Unavailable feed hides retained decisions and raw lines')
                    check(page.locator('#policy-configured').is_visible(), 'Verified policy remains distinct from unavailable log evidence')
                    page.wait_for_function('()=>!document.querySelector("#policy-probe").disabled', timeout=12000)
                    check('Confirmed in the log' not in page.locator('#policy-probe-result').inner_text(),
                          'Cooldown never reasserts correlation from unavailable retained events')
                    fixture.update(policy_status='unavailable')
                    page.locator('#observer-refresh').click(); page.locator('#policy-configured').wait_for(state='hidden')
                    check(page.locator('#policy-unverified').is_visible(), 'Missing policy is explicitly unverified')
                    fixture.update(status='available', policy_status='unsupported')
                    page.locator('#observer-refresh').click(); page.get_by_text('Live evidence', exact=True).wait_for()
                    check(page.locator('#policy-configured').is_hidden(), 'Unsupported policy makes no configured-permissions claim')
                    page.locator('#observer-close').click()
                    check(page.evaluate('document.activeElement.id') == 'observer-open', 'Closing returns focus')
                    page.close()
                    # A fresh page has no cooldown; test generic403 distinctly.
                    fixture.update(status='available', policy_status='available', denial=False, probe_status='unverified')
                    page = browser.new_page(viewport={'width': width, 'height': height})
                    page.goto(f'http://127.0.0.1:{server.server_port}/'); page.wait_for_load_state('networkidle'); page.locator('#observer-open').click()
                    page.locator('#policy-probe').wait_for(state='visible'); page.wait_for_function('()=>!document.querySelector("#policy-probe").disabled')
                    page.locator('#policy-probe').click(); page.get_by_text('No block confirmed', exact=True).wait_for()
                    check(page.locator('.policy-event[data-denied="true"]').count() == 0, 'Generic403 does not manufacture a policy block')
                    page.locator('#observer-close').focus(); page.keyboard.press('Escape')
                    check(not page.locator('#observer-drawer').evaluate('(el)=>el.open'), 'Escape closes drawer')
                    page.close()
                check(table.game.public() == initial, 'Observer checks preserve all game state')
                check(not report['errors'], 'No browser JavaScript errors')
                report['passed'] = True
            finally:
                browser.close()
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)
        (output/'report.json').write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']), 'errors': report['errors'], 'output': str(output)}))


if __name__ == '__main__':
    main()
