#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise the original authenticated Hermes dashboard in a separate test sandbox.

Reads native pages and sends exactly one harmless arithmetic prompt through the
native Chat terminal. No game actions, speech, robot controls, configuration,
file writes, installs, toggles, or service restarts are requested. Login values
are read privately; credentials, cookies, tickets, and filled login forms are
never written to the report. Run only after the dedicated test endpoints exist.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
PROMPT = 'What is two plus two? Answer briefly.'
SKILLS = {'dnd-conversation', 'dnd-action-rules', 'dnd-narration', 'reachy-capabilities'}
PAGES = {'/chat', '/sessions', '/files', '/analytics', '/models', '/logs', '/cron', '/skills',
         '/plugins', '/mcp', '/channels', '/webhooks', '/pairing', '/profiles', '/config',
         '/env', '/system', '/docs', '/kanban', '/achievements'}
ANSI = re.compile(r'\x1b(?:\][^\x07]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-_])')


def read_credentials(path):
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError('The dashboard login file must be readable only by its owner.')
    raw = path.read_text().strip()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = {}
        for line in raw.splitlines():
            match = re.match(r'^\s*([\w -]+)\s*[:=]\s*(.*?)\s*$', line)
            if match:
                value[match[1].lower().replace(' ', '_')] = match[2].strip('\"\'')
    if not isinstance(value, dict):
        raise ValueError('The private login file must contain username and password fields.')
    username = value.get('username') or value.get('user') or value.get('DND_DASHBOARD_USERNAME')
    password = value.get('password') or value.get('DND_DASHBOARD_PASSWORD')
    if not isinstance(username, str) or not username or not isinstance(password, str) or not password:
        raise ValueError('The private login file must contain username and password fields.')
    return username, password


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-url', default='http://127.0.0.1:8794')
    parser.add_argument('--dashboard-url', default='http://127.0.0.1:8793')
    parser.add_argument('--credentials', type=Path, default=ROOT / 'runtime/openshell/dashboard-login.txt')
    parser.add_argument('--output', type=Path, default=ROOT / 'runtime/native-dashboard-browser-check.json')
    parser.add_argument('--chromium', default=os.environ.get('DND_TEST_CHROMIUM'))
    parser.add_argument('--chat-timeout', type=int, default=90)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    app_url, native_url = args.app_url.rstrip('/'), args.dashboard_url.rstrip('/')
    app_host, native_host = urlsplit(app_url), urlsplit(native_url)
    if (app_host.scheme not in ('http', 'https') or native_host.scheme not in ('http', 'https')
            or app_host.hostname != native_host.hostname or app_host.port == native_host.port):
        parser.error('Use separate local service ports on the same HTTP(S) hostname.')
    report = {'passed': False, 'live_native': True, 'checks': [], 'pages': [], 'page_errors': [],
              'console_errors': [], 'http_failures': [], 'external_failures': [],
              'blocked_mutations': [], 'allowed_posts': [], 'chat_prompt_sent': False}
    private_values = []
    browser = None
    context = None
    phase = 'setup'
    pty_buffer = ''
    pty_seen = False
    pty_profiles = []

    def safe_message(value):
        text = str(value)
        for secret in private_values:
            if secret:
                text = text.replace(secret, '[redacted]')
        text = re.sub(r'(?:https?|wss?)://[^\s\"\'<>]+',
                      lambda match: urlsplit(match[0]).scheme + '://' + (urlsplit(match[0]).hostname or '') + urlsplit(match[0]).path,
                      text)
        text = re.sub(r'(?i)(password|token|ticket|authorization|api[_-]?key)(\s*[:=]\s*)[^\s,;]+', r'\1\2[redacted]', text)
        text = re.sub(r'\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?\b', '[redacted]', text)
        return text[:1500]

    def check(value, label):
        if not value:
            raise AssertionError(label)
        report['checks'].append(label)

    def native_json(frame, path):
        # Keep native authentication inside the document. Never return its
        # session token or cookies to Python or put them in a query string.
        result = None
        for attempt in range(3):
            try:
                frame.wait_for_load_state('domcontentloaded')
                result = frame.evaluate('''async (path)=>{
            const headers={};
            if(window.__HERMES_SESSION_TOKEN__)headers['X-Hermes-Session-Token']=window.__HERMES_SESSION_TOKEN__;
            const response=await fetch(path,{credentials:'include',headers});
            let data=null;try{data=await response.json();}catch{}
            return {status:response.status,data};
        }''', path)
                break
            except Exception as error:
                if 'Execution context was destroyed' not in str(error) or attempt == 2:
                    raise
                frame.wait_for_timeout(250)
        if result['status'] != 200:
            raise AssertionError(f'Authenticated native read failed: {urlsplit(path).path} HTTP {result["status"]}')
        return result['data']

    def watch_websocket(socket):
        nonlocal pty_seen
        parsed = urlsplit(socket.url)
        if parsed.path != '/api/pty':
            return
        pty_seen = True
        profile = parse_qs(parsed.query).get('profile', [''])[0]
        pty_profiles.append(profile in ('', 'default'))
        def received(payload):
            nonlocal pty_buffer
            chunk = payload.decode('utf-8', 'replace') if isinstance(payload, bytes) else str(payload)
            pty_buffer = (pty_buffer + chunk)[-131072:]
        socket.on('framereceived', received)

    try:
        username, password = read_credentials(args.credentials)
        private_values.extend([username, password])
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=args.chromium,
                args=['--no-sandbox', '--disable-dev-shm-usage'])
            anonymous = browser.new_context()
            for path in ('/api/config', '/api/sessions'):
                response = anonymous.request.get(native_url + path, max_redirects=0)
                check(response.status in (401, 403), f'Native authentication blocks anonymous {path}')
            for path in ('/hermes/api/config', '/hermes/api/env', '/api/config'):
                response = anonymous.request.get(app_url + path, max_redirects=0)
                check(response.status in (403, 404), f'Game port does not proxy administrative {path}')
            anonymous.close()

            context = browser.new_context(viewport={'width':1600, 'height':1050})
            def route_request(route):
                request = route.request
                path = urlsplit(request.url).path
                if request.method not in ('GET', 'HEAD', 'OPTIONS'):
                    native = urlsplit(request.url).netloc == native_host.netloc
                    if native and request.method == 'POST' and path in ('/auth/password-login', '/api/auth/ws-ticket'):
                        report['allowed_posts'].append(path)
                    else:
                        report['blocked_mutations'].append({'method':request.method,'path':path})
                        route.abort('blockedbyclient')
                        return
                route.continue_()
            context.route('**/*', route_request)
            page = context.new_page()
            page.on('pageerror', lambda error: report['page_errors'].append(safe_message(error)))
            page.on('console', lambda message: report['console_errors'].append(
                {'phase':phase,'message':safe_message(message.text)}) if message.type == 'error' else None)
            def response_seen(response):
                if response.status < 400:
                    return
                parsed = urlsplit(response.url)
                entry={'phase':phase,'path':parsed.path,'status':response.status}
                if parsed.netloc in (native_host.netloc,app_host.netloc):
                    report['http_failures'].append(entry)
                else:
                    report['external_failures'].append(entry)
            page.on('response', response_seen)
            page.on('websocket', watch_websocket)
            page.goto(app_url + '/', wait_until='domcontentloaded')
            page.wait_for_function('()=>typeof state!=="undefined" && state!==null')
            original = page.evaluate('()=>({session:state.session_id,revision:state.revision,players:state.players,status:state.status})')
            check(page.locator('#observer-drawer').is_hidden(), 'Native dashboard starts closed')
            page.locator('#observer-open').click()
            page.locator('#observer-hermes-tab').click()
            frame = page.frame_locator('#observer-hermes-frame')
            frame.locator('input[name="username"]').wait_for(timeout=20000)
            check(page.locator('#observer-hermes-frame').get_attribute('src') == native_url + '/sessions',
                  'Drawer embeds the real native server on its separate port')
            check('Native dashboard' in page.locator('#observer-mode').inner_text(), 'Drawer identifies the native dashboard')
            phase = 'login'
            frame.locator('input[name="username"]').fill(username)
            frame.locator('input[name="password"]').fill(password)
            frame.get_by_role('button', name='Sign in', exact=True).click()
            frame.locator('nav a[href="/sessions"]').wait_for(timeout=20000)
            actual = page.locator('#observer-hermes-frame').element_handle().content_frame()
            check(actual.evaluate('()=>window.__HERMES_AUTH_REQUIRED__===true'), 'Original Hermes uses its native authenticated mode')
            check(not actual.evaluate('()=>Boolean(window.__HERMES_GAME_VIEWER__)'), 'Native server exposes the original dashboard rather than the game-viewer adapter')
            paths = frame.locator('nav a').evaluate_all('(nodes)=>nodes.map(node=>new URL(node.href).pathname)')
            check({'/chat','/sessions','/files','/models','/logs','/skills','/config','/env','/system','/docs'} <= set(paths),
                  'Original sidebar exposes Chat and the full management pages')
            report['native_navigation_paths']=paths
            check(set(paths) <= PAGES, 'All visible navigation targets are known read-only test routes')
            baseline_sessions = native_json(actual, '/api/sessions?limit=100&order=recent')
            baseline_ids = {row['id'] for row in baseline_sessions.get('sessions', [])}
            report['initial_session_count'] = baseline_sessions.get('total')
            check(bool(baseline_ids), 'Original Sessions has existing game history')
            if frame.locator('input[type="password"]').count()==0:
                screenshot=args.output.parent/'native-dashboard-sessions.png'
                page.screenshot(path=str(screenshot))
                report['screenshot']=str(screenshot)

            # Traverse the native SPA links to preserve normal authenticated
            # navigation. Never press an administrative action or setting.
            for path in [item for item in paths if item != '/chat']:
                phase = path
                print('Checking native page ' + path, flush=True)
                errors_before = len(report['http_failures'])
                frame.locator('nav a[href="' + path + '"]').click()
                actual.wait_for_url(native_url + path, wait_until='domcontentloaded')
                page.wait_for_timeout(1000)
                text = frame.locator('body').inner_text()
                check('This viewer only permits' not in text and 'Session token unavailable' not in text,
                      'Original page has no adapter denial or missing-token banner: ' + path)
                if path == '/models':
                    actual.wait_for_function('()=>document.body.textContent.toLowerCase().includes("nemotron")',timeout=10000)
                    text = frame.locator('body').inner_text()
                    check('(unset)(unset)' not in text.replace(' ',''), 'Models has a configured local model')
                elif path == '/skills':
                    skills = native_json(actual, '/api/skills')
                    entries = skills if isinstance(skills,list) else skills.get('skills',[])
                    check(SKILLS <= {skill.get('name') for skill in entries}, 'Original Skills contains the four gameplay documents')
                    report['game_skill_count'] = 4
                elif path == '/docs':
                    check(page.locator('#observer-native-link').get_attribute('target') == '_blank'
                          and page.locator('#observer-native-link').get_attribute('href') == native_url + '/sessions',
                          'The drawer offers a native-dashboard new-tab fallback for embedded Documentation')
                    report['documentation_iframe_count'] = frame.locator('iframe').count()
                check(not any(entry['status']==403 for entry in report['http_failures'][errors_before:]),
                      'Native page does not hit adapter-style HTTP403: ' + path)
                report['pages'].append(path)

            phase = 'chat'
            print('Checking native Chat with one arithmetic question', flush=True)
            frame.locator('nav a[href="/chat"]').click()
            actual.wait_for_url(native_url + '/chat')
            terminal = frame.locator('.hermes-chat-xterm-host textarea.xterm-helper-textarea')
            terminal.wait_for(state='attached',timeout=20000)
            ready_deadline = time.monotonic()+25
            while time.monotonic()<ready_deadline:
                plain=ANSI.sub('',pty_buffer)
                if re.search(r'Ask me anything|Try ["“]|Type (?:your |a )?message',plain):
                    break
                page.wait_for_timeout(300)
            check(pty_seen and bool(pty_buffer), 'Native Chat opens its real PTY WebSocket')
            check(all(pty_profiles), 'Native Chat uses the default Hermes profile')
            check(re.search(r'Ask me anything|Try ["“]|Type (?:your |a )?message',ANSI.sub('',pty_buffer)),
                  'Native PTY reaches an interactive chat composer')
            check('Session token unavailable' not in frame.locator('body').inner_text(), 'Chat has no missing-session-token banner')
            terminal.focus()
            terminal.press_sequentially(PROMPT,delay=15)
            terminal.press('Enter')
            report['chat_prompt_sent'] = True
            started = time.monotonic()
            answer = None
            while time.monotonic()-started < args.chat_timeout:
                listing = native_json(actual, '/api/sessions?limit=100&order=recent')
                candidates = [row for row in listing.get('sessions',[]) if row['id'] not in baseline_ids]
                for row in candidates[:10]:
                    ident=row['id']
                    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,150}',ident):
                        continue
                    messages=native_json(actual,'/api/sessions/'+ident+'/messages').get('messages',[])
                    asked=False
                    for message in messages:
                        content=message.get('content')
                        if message.get('role')=='user' and isinstance(content,str) and PROMPT in content:
                            asked=True
                        elif asked and message.get('role')=='assistant' and isinstance(content,str) and content.strip():
                            answer=content.strip()
                            break
                    if answer: break
                if answer: break
                page.wait_for_timeout(700)
            check(answer is not None, 'The native PTY question produces a stored assistant reply')
            check(bool(re.search(r'\b(?:4|four)\b',answer,re.I)), 'The native Hermes model answers the arithmetic question correctly')
            report['chat_reply']=safe_message(answer)
            report['chat_latency_seconds']=round(time.monotonic()-started,2)
            page.locator('#observer-close').click()
            final=page.evaluate('()=>({session:state.session_id,revision:state.revision,players:state.players,status:state.status})')
            check(original==final,'Native dashboard inspection and separate Chat leave the D&D encounter unchanged')
            check(not report['blocked_mutations'],'No administrative mutation was attempted')
            check(not report['page_errors'],'No native browser JavaScript errors')
            check(not report['http_failures'],'All local dashboard HTTP requests succeeded after login')
            report['passed']=True
            browser.close();browser=None
    except Exception as error:
        report['failure']=safe_message(error)
        # Record only a scrubbed, short startup excerpt if Chat could not boot.
        if phase=='chat' and not report['chat_prompt_sent']:
            report['pty_startup_excerpt']=safe_message(ANSI.sub('',pty_buffer)[-1500:])
    finally:
        if browser is not None:
            try: browser.close()
            except Exception: pass
        args.output.write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report))
    return 0 if report['passed'] else 1


if __name__=='__main__':
    sys.exit(main())
