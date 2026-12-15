#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read-only live check of native Hermes session expansion (requires operator login).

Only the sign-in POST is permitted. No chat, game, configuration or robot action
is submitted. Credentials are read locally and never included in the report.
"""
import argparse
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game-url', default='http://127.0.0.1:8790')
    parser.add_argument('--login-file', type=Path, required=True)
    parser.add_argument('--browser-executable')
    parser.add_argument('--output', type=Path, default=Path('runtime/native-session-browser-check.json'))
    args = parser.parse_args()
    credentials = dict(line.split(': ', 1) for line in args.login_file.read_text().splitlines()
                       if line.startswith(('Username: ', 'Password: ')))
    report = {'passed': False, 'checks': [], 'js_errors': [], 'blocked_writes': []}
    def check(value, description):
        assert value, description
        report['checks'].append(description)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as pw:
            options = {'headless': True, 'args': ['--no-sandbox', '--disable-dev-shm-usage']}
            if args.browser_executable:
                options['executable_path'] = args.browser_executable
            browser = pw.chromium.launch(**options)
            try:
                context = browser.new_context(viewport={'width': 1600, 'height': 1050})
                dashboard_origin = None
                def allow_reads(route):
                    request = route.request
                    url = urlsplit(request.url)
                    login_allowed = (request.method == 'POST' and url.path == '/auth/password-login'
                                     and f'{url.scheme}://{url.netloc}' == dashboard_origin)
                    if request.method not in ('GET', 'HEAD', 'OPTIONS') and not login_allowed:
                        report['blocked_writes'].append({'method': request.method, 'path': url.path})
                        route.abort()
                    else:
                        route.continue_()
                context.route('**/*', allow_reads)
                page = context.new_page()
                page.on('pageerror', lambda err: report['js_errors'].append(str(err)))
                before = context.request.get(args.game_url + '/api/state').json()
                page.goto(args.game_url, wait_until='networkidle')
                page.locator('#observer-open').click()
                page.locator('#observer-hermes-tab').click()
                expect(page.locator('#observer-hermes-frame')).to_have_attribute('src', re.compile(r'^https?://'))
                iframe_url = page.locator('#observer-hermes-frame').get_attribute('src')
                parsed = urlsplit(iframe_url)
                dashboard_origin = f'{parsed.scheme}://{parsed.netloc}'
                frame = page.frame_locator('#observer-hermes-frame')
                frame.locator('input[name="username"]').fill(credentials['Username'])
                frame.locator('input[name="password"]').fill(credentials['Password'])
                frame.get_by_role('button', name='Sign in', exact=True).click()
                frame.get_by_text('History', exact=True).wait_for()
                sessions = context.request.get(dashboard_origin + '/api/sessions?limit=50&offset=0').json()['sessions']
                recent = [s for s in sessions if not s['is_active']][:5]
                chosen = next(s for s in recent if s['id'].startswith('dnd-') and s['message_count'] >= 2)
                card = frame.get_by_role('button', name='Open session: ' + chosen['title'], exact=True)
                panel = frame.locator('[id="recent-session-' + chosen['id'] + '"]')
                message_url = dashboard_origin + '/api/sessions/' + chosen['id'] + '/messages'
                with page.expect_response(lambda r: r.url == message_url and r.request.method == 'GET') as response:
                    card.click()
                check(response.value.status == 200, 'Recent card fetches the selected session transcript')
                messages = response.value.json()['messages']
                expect(card).to_have_attribute('aria-expanded', 'true')
                expect(panel.get_by_text(re.compile('^user$', re.I)).first).to_be_visible()
                expect(panel.get_by_text(re.compile('^assistant$', re.I)).first).to_be_visible()
                transcript = panel.text_content()
                for role in ('user', 'assistant'):
                    matching = [m for m in messages if m['role'] == role]
                    for message in (matching[0], matching[-1]):
                        content = message['content']
                        if role == 'user' and ' · request ' in content.split('\n', 1)[0]:
                            heading, body = content.split('\n\n', 1)
                            check(heading in transcript, 'Request heading identifies the player, location and call')
                            # Native Markdown renders JSON inside the fence, without its delimiters.
                            content = body.split('\n', 1)[1].rsplit('\n', 1)[0]
                        check(content in transcript, f'Native transcript shows the full stored {role} message')
                check(len(messages) == chosen['message_count'], 'Native transcript returns every message in the adventure')
                page.screenshot(path=str(args.output.with_suffix('.png')))
                card.click()
                expect(panel).to_be_hidden()
                card.focus()
                card.press('Enter')
                expect(panel.get_by_text(re.compile('^assistant$', re.I)).first).to_be_visible()
                card.press('Space')
                expect(panel).to_be_hidden()
                check(True, 'Mouse click, Enter and Space expand and collapse recent sessions')

                # Native History still uses the same renderer, including older pages.
                frame.get_by_text('History', exact=True).click()
                title = frame.get_by_text(chosen['title'], exact=True)
                with page.expect_response(lambda r: r.url == message_url):
                    title.click()
                expect(frame.get_by_text(re.compile('^assistant$', re.I)).first).to_be_visible()
                title.click()
                check(True, 'History can still open and close the same adventure')
                frame.get_by_text('Overview', exact=True).click()

                # A temporary API error must appear; reopening retries instead of hanging.
                context.route(message_url, lambda route: route.fulfill(status=503, json={'detail': 'Test unavailable'}))
                card.click()
                expect(panel).to_contain_text('503')
                card.click()
                context.unroute(message_url)
                card.click()
                expect(panel.get_by_text(re.compile('^assistant$', re.I)).first).to_be_visible()
                check(True, 'Transcript failures are visible and reopening retries successfully')
                card.click()

                page.set_viewport_size({'width': 430, 'height': 932})
                card.click()
                expect(panel.get_by_text(re.compile('^assistant$', re.I)).first).to_be_visible()
                check(True, 'Recent transcript opens in the narrow drawer layout')
                expect(page.locator('#observer-policy-status')).to_have_text('Live evidence')
                check(True, 'OpenShell logs remain connected')
                after = context.request.get(args.game_url + '/api/state').json()
                stable = ('session_id', 'revision', 'players', 'current_player_id', 'action_count', 'pending_check', 'status', 'messages')
                check(all(before[k] == after[k] for k in stable), 'Adventure state unchanged throughout the browser check')
                check(not report['js_errors'], 'No JavaScript errors')
                check(not report['blocked_writes'], 'No mutation was attempted except operator sign-in')
                report['passed'] = True
            finally:
                browser.close()
    finally:
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
