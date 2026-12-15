#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Capture five independent heroes using an isolated adventure and a fixed die roll.

Requires Playwright and Chromium. The default is an offline preview;
--live-hermes uses your configured local model for one narration. Neither mode
contacts Reachy, audio services, or a running adventure. Provenance stays visible.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'docs/images/gameplay.png',
                        help='PNG destination (default: docs/images/gameplay.png in this checkout)')
    parser.add_argument('--chromium', default=os.environ.get('DND_TEST_CHROMIUM'),
                        help='Chromium executable; otherwise use Playwright’s installed browser')
    parser.add_argument('--live-hermes', action='store_true',
                        help='Use the configured local Hermes model; fail if narration falls back')
    parser.add_argument('--width', type=int, default=1600, help='Viewport width (default: 1600)')
    parser.add_argument('--height', type=int, default=1040, help='Viewport height (default: 1040)')
    args = parser.parse_args()
    if args.width < 800 or args.height < 740:
        parser.error('Use a desktop viewport of at least 800 × 740.')

    # Import optional dependencies after parsing so --help also works without them.
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        parser.error('Install Playwright first: python -m pip install playwright; '
                     'then run python -m playwright install chromium')
    sys.path.insert(0, str(ROOT))
    from app import Table, make_handler
    from engine import Encounter

    class PreviewNarrator:
        def health(self):
            return {'available': False, 'mode': 'scripted', 'name': 'Prepared local preview'}

        def narrate(self, context):
            return {'text': context['fallback_text'], 'source': 'scripted'}

        def interpret(self, context):
            return {'kind': 'clarify', 'source': 'scripted',
                    'text': 'Choose a suggested action for this offline preview.'}

    narrator = PreviewNarrator()
    if args.live_hermes:
        from hermes import HermesNarrator
        narrator = HermesNarrator()
        if not narrator.health()['available']:
            parser.error('The configured Hermes model is unavailable. Start it first, or omit --live-hermes.')
        narrator.diagnostics_path = ROOT / 'runtime/capture-ui-hermes.jsonl'
    table = Table(narrator=narrator, speech=None)
    names = ['Adi', 'Mira', 'Sol', 'Kai', 'Luna']
    heroes = ['fighter', 'rogue', 'wizard', 'fighter', 'wizard']
    table.game = Encounter(len(names), names=names, roller=lambda: 17)

    class PreviewHandler(make_handler(table)):
        def do_GET(self):
            if urlparse(self.path).path in ('/api/audio', '/api/audio/outputs'):
                return self.json_reply(200, {'selected': 'reachy', 'outputs': [{'id': 'reachy', 'label': 'Reachy Mini'}],
                                            'available': False, 'volume': None, 'muted': False,
                                            'error': 'Audio is disabled in this local preview.'})
            return super().do_GET()

        def do_POST(self):
            if urlparse(self.path).path in ('/api/audio', '/api/audio/outputs'):
                return self.json_reply(503, {'available': False, 'volume': None,
                                            'error': 'Audio is disabled in this local preview.'})
            return super().do_POST()

        def log_message(self, format, *args):
            pass

    # Port 0 chooses a free loopback port; it cannot reset an existing game.
    server = ThreadingHTTPServer(('127.0.0.1', 0), PreviewHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    errors = []
    output = args.output.expanduser().resolve()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, executable_path=args.chromium, args=['--no-sandbox'])
            try:
                page = browser.new_page(viewport={'width': args.width, 'height': args.height},
                                        device_scale_factor=1)
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(f'http://127.0.0.1:{server.server_port}/', wait_until='networkidle')
                page.evaluate('document.fonts.ready')
                for hero in heroes:
                    page.locator(f'[data-hero-id="{hero}"]').click()
                    page.wait_for_function('document.querySelector("#waiting").hidden')
                page.locator('[data-action-id="shield"]').click()
                page.wait_for_function('document.querySelector("#waiting").hidden')
                assert table.state()['last_roll'] is None, 'A suggestion must not roll the die.'
                page.locator('#dice-roll-button').click()
                page.wait_for_function('''() => document.querySelector('#waiting').hidden
                    && document.querySelector('#die-number').textContent === 'D20 result: 17'
                    && document.querySelector('#dice-tray').getAttribute('aria-busy') === 'false'
                    && document.querySelector('#adventure-map').dataset.settled === 'true'
                    && JSON.stringify([...document.querySelectorAll('.map-mini')].map(mini => Number(mini.dataset.stage)))
                        === JSON.stringify([1, 0, 0, 0, 0])
                ''', timeout=15000)
                if args.live_hermes:
                    assert any(message.get('source') == 'hermes' for message in table.state()['messages']), \
                        'Hermes used a prepared fallback; rerun or capture the default offline preview.'
                state = table.state()
                assert state['turn'] == 0, 'Mira is still at her own gate.'
                assert state['current_player_id'] == '2'
                assert [player['journey_stage'] for player in state['players']] == [1, 0, 0, 0, 0]
                assert [player['hp'] for player in state['players']] == [3] * len(names)
                assert state['action_count'] == 1
                assert page.locator('.map-mini').count() == len(names)
                assert page.locator('#choices .choice-button').count() == 3
                assert page.locator('#hero-class').inner_text() == 'Mira · Rogue'
                assert page.locator('#roll-result').inner_text() == 'Adi: Success'
                assert not page.evaluate('document.documentElement.scrollWidth > innerWidth + 1')
                assert not errors, f'Browser JavaScript errors: {errors}'
                # Let final layout/paint complete, without changing UI text or styles.
                page.mouse.move(0, 0)
                page.evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
                output.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(output), full_page=True)
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    print(json.dumps({'screenshot': str(output), 'width': args.width, 'height': args.height,
                      'bytes': output.stat().st_size, 'javascript_errors': errors,
                      'mode': 'isolated live Hermes' if args.live_hermes else 'isolated offline preview',
                      'players': len(names), 'current_player': 'Mira', 'current_step': 1, 'die': 17,
                      'hero_positions': {player['name']: player['journey_stage'] for player in state['players']}}, indent=2))


if __name__ == '__main__':
    main()
