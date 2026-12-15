#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Verify independent hero journeys through the real API/UI using inert fixtures.

The legacy filename is retained for existing CI commands. No shared HP rules
remain. Uses deterministic dice and prepared narration; never invokes hardware.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import Table, make_handler
from engine import Encounter
from playwright.sync_api import sync_playwright
CHROMIUM = os.environ.get('DND_TEST_CHROMIUM')

class Narrator:
    def __init__(self):
        self.release = threading.Event()
        self.release.set()
    def health(self):
        return {'available': True, 'mode': 'hermes', 'name': 'Isolated browser fixture'}
    def narrate(self, context):
        if not self.release.wait(timeout=12):
            raise TimeoutError('The fixture did not release final narration.')
        time.sleep(.25)
        return {'text': context['fallback_text'], 'source': 'scripted'}
    def interpret(self, context):
        return {'text': 'Each hero has three HP and follows their own path.', 'kind': 'reply', 'source': 'scripted'}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--final-narration-only', action='store_true')
    mode.add_argument('--hp-layout-only', action='store_true', help='Check setup, HP handoff, and responsive layout with at most two actions per game')
    args=parser.parse_args()
    (ROOT / 'runtime').mkdir(exist_ok=True)
    report = {'passed': False, 'fixture_only': True, 'checks': [], 'errors': [], 'games': []}
    def check(condition, label):
        assert condition, label
        report['checks'].append(label)
    table = Table(Narrator(), speech=None)
    class Handler(make_handler(table)):
        def do_GET(self):
            if urlparse(self.path).path in ('/api/audio', '/api/audio/outputs'):
                return self.json_reply(200, {'selected': 'reachy', 'outputs': [{'id': 'reachy', 'label': 'Reachy Mini'}],
                                            'available': False, 'volume': None, 'muted': False, 'error': 'Audio disabled for this test.'})
            return super().do_GET()
        def do_POST(self):
            if urlparse(self.path).path in ('/api/audio', '/api/audio/outputs'):
                return self.json_reply(503, {'available': False, 'volume': None, 'error': 'Audio disabled for this test.'})
            return super().do_POST()
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler); server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    def idle(page):
        page.wait_for_function('()=>state && !requestPending && !state.busy && !die.running', timeout=12000)
    def settled(page):
        expected = [member['journey_stage'] for member in table.state()['players']]
        page.wait_for_function('positions=>document.querySelector("#adventure-map").dataset.settled==="true" && JSON.stringify([...document.querySelectorAll(".map-mini")].map(el=>Number(el.dataset.stage)))===JSON.stringify(positions)', arg=expected, timeout=7000)
    def mechanics():
        s=table.state()
        return {key:s[key] for key in ('players','turn','action_count','last_roll','current_player_id')}
    def no_overlap(page):
        return page.locator('.map-mini').evaluate_all('''nodes=>{
            const boxes=nodes.map(node=>node.getBoundingClientRect());
            return boxes.every((a,i)=>boxes.every((b,j)=>i===j || a.right<=b.left+.5 || b.right<=a.left+.5 || a.bottom<=b.top+.5 || b.bottom<=a.top+.5));
        }''')
    def personal_health(page, label):
        current=table.state()
        members=current['players']
        roster=page.locator('#hero-roster')
        if len(members)==1:
            member=members[0]
            check(roster.is_hidden(),label+': solo does not duplicate its health in a roster')
            check(page.locator('#party-health').is_visible()
                  and page.locator('#hp-value').inner_text()==f"HP {member['hp']} / {member['max_hp']}"
                  and member['name'] in page.locator('#hero-class').inner_text(),
                  label+': solo health is visible and identified by the hero name')
            return
        check(roster.is_visible() and page.locator('#party-health').is_hidden(),
              label+': multiplayer shows named health rows instead of an ambiguous shared bar')
        rows=roster.locator('.hero-roster-item')
        check(rows.count()==len(members),label+': every player has one health row')
        expected_owner=current.get('current_player_id') if current['status']=='active' or current.get('busy') else None
        terminal_labels={'victory':'Treasure','retreat':'Retreated','escape':'Escaped'}
        for index, member in enumerate(members):
            row=rows.nth(index)
            check(row.get_attribute('data-player-id')==member['id']
                  and row.locator('.hero-roster-name').inner_text()==member['name']
                  and row.locator('.hero-roster-detail').inner_text()==f"HP {member['hp']} / {member['max_hp']}",
                  label+': '+member['name']+' keeps their own named HP in a stable row')
            is_owner=str(member['id'])==str(expected_owner)
            check((row.get_attribute('data-active')=='true')==is_owner
                  and (row.get_attribute('aria-current')=='true')==is_owner,
                  label+': '+member['name']+' highlight follows actual turn ownership')
            status=row.locator('.hero-roster-state').inner_text()
            if is_owner:
                check(status=='Your turn',label+': the acting hero is labeled Your turn')
            elif member['status'] in terminal_labels:
                check(status==terminal_labels[member['status']],label+': '+member['name']+' keeps their finished status')
            elif current['status']=='active' or current.get('busy'):
                check(status!='Your turn',label+': waiting heroes are not labeled Your turn')
        if current['status']=='setup':
            choosing=rows.filter(has=page.locator('.hero-roster-state',has_text='Choosing'))
            check(choosing.count()==1 and choosing.get_attribute('data-player-id')==page.locator('#active-player').input_value(),
                  label+': setup identifies the one hero currently being chosen')
        check(roster.evaluate('''node=>{
            const bounds=node.getBoundingClientRect();
            return [...node.querySelectorAll('.hero-roster-item')].every(row=>{
                const card=row.getBoundingClientRect();
                const hp=row.querySelector('.hero-roster-detail').getBoundingClientRect();
                return card.left>=bounds.left-.5 && card.right<=bounds.right+.5
                    && hp.left>=card.left-.5 && hp.right<=card.right+.5
                    && hp.top>=card.top-.5 && hp.bottom<=card.bottom+.5;
            });
        }'''),label+': personal HP text is not clipped within its rows')
        check(not page.evaluate('()=>document.documentElement.scrollWidth>innerWidth+1'),
              label+': health rows introduce no horizontal page overflow')
        if page.viewport_size['width']<=800:
            edge=page.locator('#observer-open').bounding_box()['x']
            right_edges=rows.locator('.hero-roster-detail').evaluate_all('(nodes)=>nodes.map(node=>node.getBoundingClientRect().right)')
            check(all(right<=edge-1 for right in right_edges),
                  label+': the fixed Hermes tab cannot cover mobile HP values while scrolling')
        check(roster.evaluate('(node)=>node.closest(".dice-status")!==null'),
              label+': personal HP rows belong to the status panel above the die')
        check(roster.bounding_box()['y']+roster.bounding_box()['height']
              <=page.locator('.dice-display').bounding_box()['y']+1,
              label+': all health rows are positioned above the die')

    browser=None
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True, executable_path=CHROMIUM, args=['--no-sandbox'])
            # A seeded late-game fixture isolates the last narration boundary:
            # Ada is already finished, while Ben is taking the final check.
            table.game=Encounter(2, names=['Ada','Ben'], heroes=['fighter','wizard'], roller=lambda:20)
            table.game.players[0].update(status='victory',journey_stage=5,attempts=5,finish_roll_total=24)
            table.game.players[1].update(journey_stage=4,hp=1,attempts=6)
            table.game.current_player_id='2';table.game._last_player_id='2'
            table.game.round_participants=['2'];table.game.round_acted=[]
            page=browser.new_page(viewport={'width':1440,'height':1050})
            page.on('pageerror',lambda error:report['errors'].append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}/');page.wait_for_load_state('networkidle')
            check('Ben' in page.locator('#hero-class').inner_text(),'Late-game fixture begins with the last active hero')
            personal_health(page,'Before final roll')
            page.locator('[data-action-id="cast_spell"]').click();idle(page)
            table.narrator.release.clear()
            page.locator('#dice-roll-button').click()
            page.wait_for_function('()=>state?.status==="complete" && state.busy && !die.running',timeout=8000)
            check(table.state()['current_player_id']=='2' and not table.state()['results_final'],
                  'Finishing roll keeps its actor until narration commits')
            check('Ben' in page.locator('#hero-class').inner_text()
                  and page.locator('#hero-roster .hero-roster-item[data-player-id="2"] .hero-roster-detail').inner_text()=='HP 1 / 3',
                  'Final narration preserves the acting hero and their own HP')
            personal_health(page,'Final narration in progress')
            check(page.locator('.map-mini[data-player-id="2"]').get_attribute('data-active')=='true',
                  'Final narration keeps the acting miniature highlighted')
            check(page.locator('#ending').is_hidden(),'Winner remains hidden until final narration finishes')
            table.narrator.release.set();idle(page);settled(page)
            check(table.state()['winner_ids']==['1'] and 'Ada wins!' in page.locator('#ending-title').inner_text(),
                  'After narration commits the ranked winner is shown')
            check('Ada' in page.locator('#hero-class').inner_text()
                  and page.locator('#hero-roster .hero-roster-item[data-player-id="1"] .hero-roster-detail').inner_text()=='HP 3 / 3',
                  'Only committed final results switch the status panel to the winner')
            personal_health(page,'Final result committed')
            page.close()
            cases=[] if args.final_narration_only else [(1,{'width':390,'height':844}),(2,{'width':1440,'height':1050}),(5,{'width':1440,'height':1050})]
            for count, viewport in cases:
                names=['Ada','Ben','Cleo','Dax','Eli'][:count]
                table.game=Encounter(count, names=names)
                rolls=[]
                def roller():
                    owner=table.game.current_player_id
                    value=1 if count>=2 and owner=='2' else 20 if owner=='1' else 19
                    rolls.append((owner,value)); return value
                table.game.roller=roller
                page=browser.new_page(viewport=viewport)
                page.on('pageerror', lambda error: report['errors'].append(str(error)))
                page.goto(f'http://127.0.0.1:{server.server_port}/'); page.wait_for_load_state('networkidle')
                check(page.locator('#player-count option').count()==5,'Setup offers one through five players')
                personal_health(page,f'{count}-player setup')
                if count==2:
                    page.screenshot(path=str(ROOT/'runtime/hp-two-player-setup.png'),full_page=True)
                for _ in range(count):
                    page.locator('[data-hero-id="fighter"]').click(); idle(page)
                settled(page)
                personal_health(page,f'{count}-player opening')
                check(no_overlap(page),'Colocated hero miniatures never overlap')
                check(page.locator('.acting-as').is_hidden(),'Active play has no manual turn selector')
                if count==5:
                    page.set_viewport_size({'width':390,'height':844}); settled(page)
                    check(no_overlap(page),'Five colocated miniatures stay separate on mobile')
                    personal_health(page,'Five-player mobile opening')
                    check(not page.evaluate('()=>document.documentElement.scrollWidth>innerWidth+1'),'Five-player setup and roster fit mobile width')
                    page.locator('#party-setup > summary').click()
                    page.locator('#player-name-5').fill('Eli')
                    page.locator('#player-name-5').focus(); page.keyboard.press('Tab')
                    check(page.locator('#new-adventure').evaluate('(node)=>node===document.activeElement'),'Keyboard reaches Start adventure after the fifth name')
                    page.locator('#new-adventure').scroll_into_view_if_needed()
                    check(page.locator('#new-adventure').is_visible(),'Five-name setup scrolls to its start button on mobile')
                    page.locator('#party-setup > summary').click()
                    page.set_viewport_size(viewport)
                before=mechanics()
                page.locator('#action-text').fill('How does health work?'); page.locator('#send-button').click(); idle(page)
                check(mechanics()==before and not rolls,'Questions leave every hero and the dice unchanged')
                while table.state()['status']=='active':
                    before=table.state(); actor=before['current_player_id']; actor_index=int(actor)-1
                    hero=before['players'][actor_index]
                    action='flee' if count==5 and actor=='3' and hero['journey_stage']==4 else 'shield'
                    prior=mechanics()
                    page.locator(f'[data-action-id="{action}"]').click(); idle(page)
                    check(mechanics()==prior,'Proposing an action changes no hero resources or positions')
                    check(page.locator('#dice-roll-button').is_enabled(),'Only explicit confirmation rolls the die')
                    page.locator('#dice-roll-button').click(); idle(page); settled(page)
                    after=table.state(); changed=after['players'][actor_index]
                    personal_health(page,f'{count}-player action {after["action_count"]}')
                    check(len(rolls)==after['action_count'],'Exactly one accepted die per confirmed action')
                    for index,member in enumerate(after['players']):
                        if index!=actor_index:
                            check(all(member[key]==before['players'][index][key] for key in ('hp','journey_stage','status','attempts')),'Another hero’s roll cannot move, damage or finish this hero')
                    check(no_overlap(page),'Hero markers stay separate at independent positions')
                    if actor=='2' and count>=2:
                        check(changed['hp']==hero['hp']-1 and changed['journey_stage']==0,'Setbacks damage only Ben and leave him at the gate')
                        check('Ben −1 HP' in page.locator('#roll-consequence').inner_text(),'Setback names the injured hero')
                    if after['status']=='active':
                        active=next(member for member in after['players'] if member['id']==after['current_player_id'])
                        check(active['status']=='active','Turn rotation skips every finished hero')
                        check(active['name'] in page.locator('#hero-class').inner_text(),
                              'The status header identifies the next hero after turn handoff')
                        check(not after.get('winner_ids') and page.locator('#ending').is_hidden(),'An individual finish does not declare the overall winner early')
                        check(page.locator('#adventure-map').get_attribute('data-treasure')=='closed','The next active hero still faces their own unopened treasure')
                    if count==5 and after['action_count']==2:
                        page.screenshot(path=str(ROOT/'runtime/hp-five-player-handoff.png'),full_page=True)
                        page.set_viewport_size({'width':390,'height':844});settled(page)
                        personal_health(page,'Five-player mobile setback handoff')
                        page.screenshot(path=str(ROOT/'runtime/hp-five-player-mobile.png'),full_page=True)
                        page.set_viewport_size(viewport);settled(page)
                    if count==5 and after['action_count']==5:
                        page.screenshot(path=str(ROOT/'runtime/individual-five-gameplay.png'),full_page=True)
                    if count==5 and after['action_count']==1:
                        check(page.locator('[data-site="gate"]').get_attribute('data-crossed')=='false','Ada’s gate success does not open Ben’s gate')
                    check(not page.evaluate('()=>document.documentElement.scrollWidth>innerWidth+1'),'Independent game fits the viewport width')
                    if args.hp_layout_only and after['action_count']>=2:
                        break
                if args.hp_layout_only:
                    report['games'].append({'players':count,'rolls':len(rolls),'layout_only':True})
                    page.close()
                    continue
                final=table.state()
                personal_health(page,f'{count}-player completion')
                check(final['results_final'] and final['winner_ids']==['1'],'Ranked winner appears only after all heroes finish')
                check(page.locator('#action-area').is_hidden(),'Completed game disables further actions')
                if count==5:
                    check([member['status'] for member in final['players']]==['victory','retreat','escape','victory','victory'],'Victory, retreat and escape coexist without ending another hero’s journey')
                    check(page.locator('#standings li').count()==5 and 'Ada wins!' in page.locator('#ending-title').inner_text(),'Final standings include every hero and name the winner')
                    check(page.locator('.map-mini[data-player-id="2"]').get_attribute('data-status')=='retreat','Retreated miniature is visibly marked')
                    check(page.locator('.map-mini[data-player-id="3"]').get_attribute('data-status')=='escape','Escaped miniature is visibly marked')
                page.screenshot(path=str(ROOT/f'runtime/individual-final-{count}.png'),full_page=True)
                report['games'].append({'players':count,'rolls':len(rolls),'winners':final['winner_ids'],'statuses':[member['status'] for member in final['players']]})
                page.locator('#reset-top').click(); idle(page)
                check(all(member['hp']==3 and member['journey_stage']==0 and member['status']=='active' for member in table.state()['players']),'Reset restores all heroes independently')
                check(page.locator('#adventure-map').get_attribute('data-celebrating')=='false','Reset cleans the celebration')
                personal_health(page,f'{count}-player reset')
                page.close()
            check(not report['errors'],'No browser JavaScript errors')
            report['passed']=True;browser.close();browser=None
    finally:
        table.narrator.release.set()
        if browser is not None:
            try: browser.close()
            except Exception: pass
        server.shutdown();server.server_close();thread.join(timeout=2)
        if args.final_narration_only:
            (ROOT/'runtime/final-narration-browser-check.json').write_text(json.dumps(report,indent=2))
        elif args.hp_layout_only:
            (ROOT/'runtime/personal-hp-layout-browser-check.json').write_text(json.dumps(report,indent=2))
        else:
            (ROOT/'runtime/independent-heroes-browser-check.json').write_text(json.dumps(report,indent=2))
            (ROOT/'runtime/shared-party-browser-check.json').write_text(json.dumps(report,indent=2))
    print(json.dumps({'passed':report['passed'],'checks':len(report['checks']),'games':report['games'],'errors':report['errors']}))
if __name__=='__main__': main()
