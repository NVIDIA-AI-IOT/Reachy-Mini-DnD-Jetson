#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check the mission observer with synthetic UI data, never inference or hardware.

Mocked presentation checks do not establish OpenShell enforcement. Use the
separate live enforcement script and real mission traces for that evidence.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from missions.dashboard import MissionManager, make_handler
from playwright.sync_api import sync_playwright


def main():
    output=ROOT/'runtime/missions';output.mkdir(exist_ok=True,parents=True)
    errors=[];checks=[]
    with tempfile.TemporaryDirectory() as temporary:
        manager=MissionManager(state=Path(temporary))
        def fixture(scenario,ident):
            # Deliberately incomplete. A model claim without independent records
            # must never make the UI say Mission verified.
            with manager.lock:
                manager.run.update(status='incomplete',finished_at=time.time(),trace=[
                    {'type':'objective','run_id':ident,'text':'Mocked presentation fixture'},
                    {'type':'tool_request','run_id':ident,'request_id':'fixture-call','tool':'speak',
                     'arguments':{'text':'<img src=x onerror="window.missionInjected=true">'}},
                    {'type':'tool_result','run_id':ident,'request_id':'fixture-call','tool':'speak',
                     'result':{'request_id':'fixture-call','ok':True,'text':'<script>window.missionInjected=true</script>'}},
                    {'type':'final','run_id':ident,'completed':True,'text':'Mock model claims completion.'}])
                manager.active=False
        manager._execute=fixture
        server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(manager))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(headless=True,executable_path=os.environ.get('DND_TEST_CHROMIUM'),args=['--no-sandbox'])
                page=browser.new_page(viewport={'width':1440,'height':1000})
                page.on('pageerror',lambda error:errors.append(str(error)))
                page.goto('http://127.0.0.1:'+str(server.server_port));page.wait_for_load_state('networkidle')
                assert page.locator('#scenario option').count()>=4
                checks.append('available missions and initial state render')
                assert page.locator('.mode').inner_text()=='Simulated actuator'
                checks.append('simulation scope remains visible')
                page.get_by_role('button',name='Run mission',exact=True).click()
                page.wait_for_function("document.getElementById('run-status').textContent === 'incomplete'")
                assert page.locator('#trace li').count()==4
                assert page.locator('#run-status').inner_text()!='Mission verified'
                checks.append('model claim without independent evidence is not verified')
                assert not page.evaluate('Boolean(window.missionInjected)')
                assert page.locator('#trace img, #trace script').count()==0
                checks.append('untrusted tool content is rendered as text')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(output/'browser-fixture-desktop.png'),full_page=True)
                page.set_viewport_size({'width':390,'height':844})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(output/'browser-fixture-mobile.png'),full_page=True)
                checks.append('desktop and mobile layouts fit viewport')
                page.locator('details.evidence summary').click()
                with page.expect_download() as download_info:
                    page.get_by_role('button',name='Download this run',exact=True).click()
                assert download_info.value.suggested_filename.endswith('.json')
                checks.append('operator can export a run')
                assert not errors,errors
                browser.close()
        finally:
            server.shutdown();server.server_close();thread.join(timeout=3)
    report={'passed':True,'mocked_ui_test':True,'live_enforcement':False,'checks':checks,'errors':errors}
    (output/'browser-fixture-check.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report))


if __name__=='__main__':main()
