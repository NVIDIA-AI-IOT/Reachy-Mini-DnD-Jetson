# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise the pinned native transcript patch with Hermes's installed React stack."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('native_transcript_patch', ROOT / 'hermes/scripts/prepare-native-dashboard.py')
patcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(patcher)
CHECKOUT = Path(os.environ.get('DND_HERMES_DIR', Path.home() / '.hermes/hermes-agent'))
UPSTREAM = CHECKOUT / 'web/src/pages/SessionsPage.tsx'


class NativeTranscriptPatchTests(unittest.TestCase):
    def test_upstream_drift_is_rejected_without_overwriting_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'web/src/pages/SessionsPage.tsx'
            target.parent.mkdir(parents=True)
            target.write_text('upstream changed')
            with self.assertRaises(SystemExit):
                patcher.prepare(Path(temporary))
            self.assertEqual(target.read_text(), 'upstream changed')

    @unittest.skipUnless(UPSTREAM.is_file() and shutil.which('node'), 'Requires the pinned Hermes frontend checkout and Node')
    def test_open_transcript_updates_without_repeat_fetch_or_stale_overwrite(self):
        modules = CHECKOUT / 'node_modules'
        if not all((modules / module).exists() for module in ('react', 'react-dom', 'jsdom', 'typescript')):
            self.skipTest('Requires the installed Hermes frontend build dependencies')
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'web/src/pages/SessionsPage.tsx'
            target.parent.mkdir(parents=True)
            shutil.copyfile(UPSTREAM, target)
            patcher.prepare(Path(temporary))
            script = Path(temporary) / 'check.cjs'
            script.write_text(REACT_CHECK)
            result = subprocess.run(['node', str(script), str(CHECKOUT), str(target)],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('Native transcript refresh checks passed', result.stdout)


REACT_CHECK = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { createRequire } = require('node:module');
const load = createRequire(process.argv[2] + '/package.json');
const ts = load('typescript');
const React = load('react');
const { JSDOM } = load('jsdom');
const dom = new JSDOM('<div id="root"></div>', {url:'http://localhost'});
global.window = dom.window;
global.document = dom.window.document;
global.IS_REACT_ACT_ENVIRONMENT = true;
const { createRoot } = load('react-dom/client');
const source = fs.readFileSync(process.argv[3], 'utf8');
const component = source.slice(source.indexOf('function SessionTranscript('), source.indexOf('function SessionRow('));
const js = ts.transpileModule(component + '\nglobalThis.Component = SessionTranscript;', {
  compilerOptions:{jsx:ts.JsxEmit.React, target:ts.ScriptTarget.ES2022}
}).outputText;
let calls = 0;
let respond = () => Promise.resolve({messages:[{content:'reply ' + calls}]});
const context = {
  React, useState:React.useState, useEffect:React.useEffect,
  useI18n:() => ({t:{sessions:{noMessages:'No messages'}}}),
  api:{getSessionMessages:() => {calls++; return respond();}},
  Spinner:() => React.createElement('span', null, 'Loading'),
  MessageList:({messages}) => React.createElement('div', null, messages.map(m => m.content).join(' | ')),
};
vm.runInNewContext(js, context);
const element = document.getElementById('root');
const root = createRoot(element);
const render = (count) => React.act(async () => {
  root.render(React.createElement(context.Component, {sessionId:'one-game', messageCount:count}));
});
(async () => {
  await render(2);
  assert.equal(calls,1);
  assert.match(element.textContent,/reply 1/);
  await render(2);
  assert.equal(calls,1,'Stable message count must not fetch repeatedly');
  await render(4);
  assert.equal(calls,2);
  assert.match(element.textContent,/reply 2/);
  respond = () => Promise.reject(new Error('temporary outage'));
  await render(6);
  assert.match(element.textContent,/temporary outage/);
  respond = () => Promise.resolve({messages:[{content:'recovered'}]});
  await render(8);
  assert.match(element.textContent,/recovered/);
  assert.doesNotMatch(element.textContent,/temporary outage/);
  let resolveOld;
  respond = () => new Promise(resolve => {resolveOld=resolve;});
  await render(10);
  respond = () => Promise.resolve({messages:[{content:'newest response'}]});
  await render(12);
  await React.act(async () => resolveOld({messages:[{content:'outdated response'}]}));
  assert.match(element.textContent,/newest response/);
  assert.doesNotMatch(element.textContent,/outdated response/);
  assert.equal(calls,6);
  await React.act(async () => root.unmount());

  // Exercise the actual patched poll block: same game, changed counts;
  // stable polls remain quiet, and changes in other recent games count too.
  const begin = source.indexOf('          const newest = r.sessions[0]?.id ?? null;');
  const endText = '          overviewCountsRef.current = counts;';
  const block = source.slice(begin, source.indexOf(endText, begin)+endText.length);
  assert.ok(begin >= 0 && block.includes(endText));
  let refreshes=0;
  const polling={r:null,newestSeenRef:{current:null},overviewCountsRef:{current:null},
    pageRef:{current:0},loadSessions:() => refreshes++,
    shouldRefreshSessions:(before,after) => before!==null && before!==after};
  const poll = (first, second=2) => {
    polling.r={sessions:[{id:'game-one',message_count:first},{id:'game-two',message_count:second}]};
    vm.runInNewContext('(() => {\n' + block + '\n})()',polling);
  };
  poll(2); assert.equal(refreshes,0);
  poll(2); assert.equal(refreshes,0);
  poll(4); assert.equal(refreshes,1);
  poll(4); assert.equal(refreshes,1);
  poll(4,4); assert.equal(refreshes,2);
  assert.match(source,/sessionId=\{session.id\} messageCount=\{session.message_count\}/);
  assert.match(source,/sessionId=\{s.id\} messageCount=\{s.message_count\}/);
  console.log('Native transcript refresh checks passed');
})().catch(err => {console.error(err); process.exitCode=1;});
'''
