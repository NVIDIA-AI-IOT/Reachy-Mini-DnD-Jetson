#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check the Sound panel against private fake devices; no model, robot or audio."""
import argparse
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import Table, make_handler
from playwright.sync_api import sync_playwright

USB_ONE = 'usb:fixture-one'
USB_TWO = 'usb:fixture-two'
LONG_LABEL = 'USB Conference Speaker with a very long manufacturer and product description ' * 3
UNSAFE_LABEL = '<img src=x onerror="window.speakerInjected=true"> USB speaker'


class InertNarrator:
    def health(self):
        return {'available': True, 'mode': 'scripted', 'name': 'Browser fixture'}

    def interpret(self, context):
        raise AssertionError('The Sound panel must not invoke a model.')

    def narrate(self, context):
        raise AssertionError('The Sound panel must not invoke a model.')


class InertAudio:
    def get_state(self):
        raise AssertionError('Audio must be served by the in-memory fixture.')

    def set_volume(self, *args, **kwargs):
        raise AssertionError('No real audio backend may run.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, default=ROOT / 'runtime/speakers-browser-check.json')
    args = parser.parse_args()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    report = {'passed': False, 'mocked_audio': True, 'checks': [], 'errors': [], 'screenshots': []}
    fixture = {'selected': 'reachy', 'outputs': [
        {'id': 'reachy', 'label': 'Reachy Mini'},
        {'id': USB_ONE, 'label': LONG_LABEL},
        {'id': USB_TWO, 'label': UNSAFE_LABEL}],
        'volumes': {'reachy': 32, USB_ONE: 68, USB_TWO: 24},
        'legacy': False, 'fail_read': False, 'fail_switch': False, 'fail_volume': False,
        'delay_read': 0, 'discovery_error': '', 'volume_unavailable': False, 'writes': []}
    table = Table(InertNarrator())
    original = table.state()

    def payload():
        selected = fixture['selected']
        available = selected in [row['id'] for row in fixture['outputs']] and not fixture['volume_unavailable']
        return {'selected': selected, 'outputs': list(fixture['outputs']),
                'available': available, 'volume': fixture['volumes'][selected] if available else None,
                'muted': fixture['volumes'].get(selected) == 0,
                'discovery_error': fixture['discovery_error'],
                **({} if available else {'error': 'Choose a speaker to repair the saved selection.' if selected is None else 'Selected speaker disconnected. Refresh speakers.'})}

    class Handler(make_handler(table, InertAudio())):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == '/api/audio/outputs':
                time.sleep(fixture['delay_read'])
                if fixture['legacy']:
                    return self.json_reply(404, {'error': 'Not found.'})
                if fixture['fail_read']:
                    return self.json_reply(503, {'error': 'Discovery unavailable.'})
                return self.json_reply(200, payload())
            if self.path == '/api/audio':
                state = payload()
                return self.json_reply(200, {key: state[key] for key in ('available', 'volume', 'muted')})
            return super().do_GET()

        def do_POST(self):
            if self.path not in ('/api/audio/outputs', '/api/audio'):
                raise AssertionError('No gameplay or speech action is allowed in this fixture.')
            data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            fixture['writes'].append({'path': self.path, 'body': data})
            time.sleep(.3)
            if self.path == '/api/audio/outputs':
                if fixture['fail_switch']:
                    return self.json_reply(503, {'error': 'Speaker unavailable.'})
                fixture['selected'] = data['output_id']
            else:
                if not fixture['legacy'] and data.get('output_id') != fixture['selected']:
                    return self.json_reply(409, {'error': 'Selected speaker changed.'})
                if fixture['fail_volume']:
                    return self.json_reply(503, {'error': 'Volume unavailable.'})
                fixture['volumes'][fixture['selected']] = data['volume']
            state = payload()
            if fixture['legacy']:
                state = {key: state[key] for key in ('available', 'volume', 'muted')}
            return self.json_reply(200, state)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{server.server_port}'

    def check(condition, label):
        assert condition, label
        report['checks'].append(label)

    def idle(page):
        page.wait_for_function("()=>document.querySelector('#volume-control').getAttribute('aria-busy')==='false'", timeout=8000)

    def volume(page, number):
        idle(page)
        page.wait_for_function("()=>!document.querySelector('#reachy-volume').disabled", timeout=8000)
        page.locator('#reachy-volume').evaluate('''(slider, value)=>{
            if(slider.disabled) throw new Error('Cannot edit volume during speaker discovery');
            slider.value=String(value);
            slider.dispatchEvent(new Event('input',{bubbles:true}));
            slider.dispatchEvent(new Event('change',{bubbles:true}));
        }''', number)
        idle(page)

    def opened(page):
        summary = page.locator('#volume-control summary')
        if not page.locator('#volume-control').evaluate('(node)=>node.open'):
            # The details toggle starts discovery asynchronously; wait for that
            # request before checking idle, which may still reflect the closed panel.
            with page.expect_response(lambda response: response.url == url + '/api/audio/outputs'
                                      and response.request.method == 'GET'):
                summary.click()
        idle(page)
        return summary

    def refresh(page):
        page.locator('#speaker-refresh').click()
        idle(page)

    def layout(page, label):
        check(page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'), f'{label}: no horizontal page overflow')
        for selector in ('.volume-panel', '#speaker-output', '#reachy-volume', '#speaker-refresh'):
            box = page.locator(selector).bounding_box()
            check(bool(box) and box['x'] >= 0 and box['x'] + box['width'] <= page.viewport_size['width'] + 1,
                  f'{label}: {selector} fits the viewport')
        for selector in ('#speaker-output', '#speaker-refresh'):
            check(page.locator(selector).evaluate('''node=>{
                const box=node.getBoundingClientRect();
                return node.contains(document.elementFromPoint(box.right-4,box.top+box.height/2));
            }'''), f'{label}: {selector} is not covered by the Hermes edge button')
        check(page.locator('#speaker-output').evaluate('(node)=>node.clientWidth<=node.parentElement.clientWidth'),
              f'{label}: long device labels stay inside panel')

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=os.environ.get('DND_TEST_CHROMIUM'), args=['--no-sandbox'])
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                page.on('pageerror', lambda error: report['errors'].append(str(error)))
                fixture['delay_read'] = .6
                page.goto(url, wait_until='domcontentloaded')
                check(page.locator('#reachy-volume').is_disabled(), 'Volume is disabled during first speaker discovery')
                page.wait_for_load_state('networkidle')
                idle(page)
                fixture['delay_read'] = 0
                summary = opened(page)
                check('Sound' in summary.inner_text(), 'Existing bottom-corner panel is named Sound')
                check(page.locator('#speaker-output').input_value() == 'reachy', 'Reachy Mini is the default selected speaker')
                check(page.locator('#speaker-output option').count() == 3, 'Detected USB speakers appear alongside Reachy')
                check(page.locator('#volume-value').inner_text() == '32%', 'Volume belongs to the selected speaker')
                check(page.locator('#speaker-hint').inner_text() == 'Speaker changes apply to the next reply.', 'Next-reply behavior is visible')
                check(page.locator('#speaker-output img, #speaker-output script').count() == 0 and not page.evaluate('Boolean(window.speakerInjected)'), 'Device labels are inert text, including HTML-like names')
                check(fixture['writes'] == [], 'Opening Sound makes no sound or volume changes')
                layout(page, 'Desktop')

                page.locator('#speaker-output').select_option(USB_ONE)
                check(page.locator('#reachy-volume').is_disabled(), 'Volume disables while switching speakers')
                check(page.locator('#speaker-output').is_disabled() and page.locator('#speaker-refresh').is_disabled(), 'Concurrent selector and refresh operations are disabled')
                idle(page)
                check(fixture['selected'] == USB_ONE and page.locator('#volume-value').inner_text() == '68%', 'Switching selects the USB device and reads its own volume')
                check(fixture['writes'][-1] == {'path': '/api/audio/outputs', 'body': {'output_id': USB_ONE}}, 'Selection sends only the opaque output ID')
                page.locator('#reachy-volume').focus()
                page.keyboard.press('ArrowRight')
                idle(page)
                check(fixture['volumes'][USB_ONE] == 69 and fixture['volumes']['reachy'] == 32, 'Keyboard volume changes affect only the selected USB speaker')
                check(fixture['writes'][-1]['body'] == {'volume': 69, 'output_id': USB_ONE}, 'Volume requests are bound to the selected device')

                page.locator('#reachy-volume').evaluate('''slider=>{
                    for(const value of [71,72]) {
                        slider.value=String(value);
                        slider.dispatchEvent(new Event('input',{bubbles:true}));
                        slider.dispatchEvent(new Event('change',{bubbles:true}));
                    }
                }''')
                idle(page)
                check(fixture['volumes'][USB_ONE] == 72 and page.locator('#volume-value').inner_text() == '72%', 'Rapid volume edits preserve the latest value')
                fixture['fail_volume'] = True
                volume(page, 81)
                check(page.locator('#reachy-volume').input_value() == '72', 'Failed volume save restores the last confirmed value')
                fixture['fail_volume'] = False

                fixture['fail_switch'] = True
                page.locator('#speaker-output').select_option(USB_TWO)
                idle(page)
                check(fixture['selected'] == USB_ONE and page.locator('#speaker-output').input_value() == USB_ONE, 'A failed switch preserves the prior speaker in the UI and host')
                check(page.locator('#volume-message').is_visible(), 'A failed switch gives a readable status message')
                fixture['fail_switch'] = False
                fixture['selected'] = 'reachy'  # A second operator changed the host selection.
                volume(page, 80)
                idle(page)
                check(fixture['volumes']['reachy'] == 32, 'A stale-tab volume write never changes the newly selected speaker')
                check(page.locator('#speaker-output').input_value() == 'reachy' and page.locator('#volume-value').inner_text() == '32%', 'A stale selection refreshes after the host rejects a bound write')

                page.locator('#speaker-output').select_option(USB_ONE)
                idle(page)
                fixture['outputs'] = [{'id': 'reachy', 'label': 'Reachy Mini'}]
                refresh(page)
                check(page.locator('#speaker-output').input_value() == USB_ONE and page.locator('#reachy-volume').is_disabled(), 'An unplugged selected device is retained and its volume disabled')
                check('unavailable' in page.locator('#speaker-output option:checked').inner_text(), 'A disconnected saved USB choice is marked unavailable')
                check(page.locator('#speaker-empty').is_visible(), 'No-USB state explains connecting to Jetson and refreshing')
                page.locator('#speaker-output').select_option('reachy')
                idle(page)
                check(page.locator('#reachy-volume').is_enabled(), 'Reachy remains selectable when there are no extra USB speakers')
                fixture['fail_read'] = True
                refresh(page)
                check(page.locator('#speaker-output').input_value() == 'reachy' and page.locator('#reachy-volume').is_disabled(), 'Failed discovery preserves the choice and disables uncertain volume')
                fixture['fail_read'] = False
                fixture['outputs'].append({'id': USB_ONE, 'label': LONG_LABEL})
                fixture['selected'] = None
                refresh(page)
                check(page.locator('#speaker-output').input_value() == '' and page.locator('#speaker-output option:checked').inner_text() == 'Choose a speaker', 'Corrupt saved selection presents a repairable placeholder')
                check(page.locator('#speaker-output').is_enabled() and page.locator('#reachy-volume').is_disabled(), 'Invalid selection permits choosing a speaker without allowing volume writes')
                page.locator('#speaker-output').select_option('reachy')
                idle(page)
                check(fixture['selected'] == 'reachy' and page.locator('#reachy-volume').is_enabled(), 'Choosing Reachy repairs an invalid host selection')
                fixture['discovery_error'] = 'USB discovery failed. Refresh speakers.'
                refresh(page)
                check(page.locator('#volume-message').inner_text() == fixture['discovery_error'], 'USB discovery error is shown separately from selected-speaker volume')
                check(page.locator('#reachy-volume').is_enabled() and page.locator('#volume-value').inner_text() == '32%', 'A USB discovery error does not disable valid Reachy volume')
                volume(page, 33)
                check(fixture['volumes']['reachy'] == 33 and page.locator('#volume-message').is_visible(), 'Reachy volume remains usable while USB discovery needs attention')
                fixture['discovery_error'] = ''
                refresh(page)
                fixture['volume_unavailable'] = True
                page.locator('#speaker-output').select_option(USB_ONE)
                idle(page)
                check(page.locator('#speaker-output').input_value() == USB_ONE and fixture['selected'] == USB_ONE and page.locator('#reachy-volume').is_disabled(), 'A persisted selection with unavailable volume remains selected')
                fixture['volume_unavailable'] = False
                refresh(page)
                check(page.locator('#reachy-volume').is_enabled(), 'Refresh recovers volume after a successful selection')
                page.locator('#speaker-output').select_option(USB_ONE)
                idle(page)
                page.reload(wait_until='networkidle')
                idle(page)
                opened(page)
                check(page.locator('#speaker-output').input_value() == USB_ONE, 'Reload restores selection from the host')
                check(page.locator('#volume-value').inner_text() == '72%', 'Reload restores selected-speaker volume')
                image = args.report.parent / 'speakers-desktop.png'
                page.screenshot(path=str(image), full_page=True)
                report['screenshots'].append(str(image))
                page.locator('#speaker-refresh').focus()
                page.keyboard.press('Escape')
                check(not page.locator('#volume-control').evaluate('(node)=>node.open') and summary.evaluate('(node)=>node===document.activeElement'), 'Escape closes Sound and restores keyboard focus')
                with page.expect_response(lambda response: response.url == url + '/api/audio/outputs'
                                          and response.request.method == 'GET'):
                    page.keyboard.press('Enter')
                idle(page)
                check(page.locator('#speaker-output').is_visible(), 'Sound can reopen with the keyboard')

                for width in (390, 320):
                    page.set_viewport_size({'width': width, 'height': 844})
                    opened(page)
                    summary.scroll_into_view_if_needed()
                    layout(page, f'Mobile {width}px')
                    image = args.report.parent / f'speakers-mobile-{width}.png'
                    page.screenshot(path=str(image), full_page=True)
                    report['screenshots'].append(str(image))

                fixture['legacy'] = True
                fixture['selected'] = 'reachy'
                page.reload(wait_until='networkidle')
                idle(page)
                opened(page)
                check(page.locator('#speaker-controls').is_hidden() and page.locator('#reachy-volume').is_enabled(), 'Older servers keep usable volume controls when the outputs route is absent')
                volume(page, 40)
                check(fixture['writes'][-1]['body'] == {'volume': 40}, 'Legacy volume API retains its original request shape')
                current = table.state()
                check(all(current[key] == original[key] for key in ('session_id', 'revision', 'players', 'turn', 'action_count', 'pending_check')),
                      'Speaker settings never mutate the adventure')
                check(all(row['path'] in ('/api/audio', '/api/audio/outputs') for row in fixture['writes']), 'No speech, roll, game or test-sound endpoint was called')
                check(not report['errors'], 'No browser JavaScript errors')
                report['passed'] = True
            finally:
                browser.close()
    except Exception as error:
        report['errors'].append(str(error))
        raise
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        args.report.write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']), 'report': str(args.report)}))


if __name__ == '__main__':
    main()
