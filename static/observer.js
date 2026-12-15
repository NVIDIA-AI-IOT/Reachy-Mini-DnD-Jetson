// SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/* Host observations and an explicit fixed probe; no browser-selected destinations. */
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const drawer = byId('observer-drawer'), opener = byId('observer-open');
  const closer = byId('observer-close'), refresh = byId('observer-refresh');
  const frame = byId('observer-hermes-frame'), hermesMessage = byId('observer-hermes-message');
  const nativeLink = byId('observer-native-link'), dashboardMode = byId('observer-mode');
  const policy = byId('observer-policy'), dashboard = byId('observer-dashboard');
  const tabs = [byId('observer-policy-tab'), byId('observer-hermes-tab')];
  const probeButton = byId('policy-probe'), probeResult = byId('policy-probe-result');
  let generation = 0, polling = null, pending = null, frameLoaded = false;
  let activeView = 'policy', lastHermes = null, lastPolicy = null;
  let probePending = false, probeUntil = 0, probeTimer = null, probeEvidence = null;
  let eventSignature = '', configSignature = '';

  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  }
  function timeLabel(timestamp) {
    if (typeof timestamp !== 'number' || !Number.isFinite(timestamp)) return '';
    return new Date(timestamp * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'});
  }
  function dashboardTarget(hermes) {
    if (hermes?.mode !== 'native') return '/hermes/sessions';
    if (!Number.isInteger(hermes.port) || hermes.port < 1 || hermes.port > 65535
        || !['http:', 'https:'].includes(window.location.protocol)) return null;
    const target = new URL('/sessions', window.location.origin);
    target.port = String(hermes.port);
    return target.href;
  }
  function unloadFrame() {
    frame.removeAttribute('src'); frame.hidden = true; frameLoaded = false;
    nativeLink.hidden = true; nativeLink.removeAttribute('href');
  }
  function showHermes(reload = false) {
    if (activeView !== 'hermes') { unloadFrame(); return; }
    const native = lastHermes?.mode === 'native';
    const target = dashboardTarget(lastHermes);
    dashboardMode.textContent = native ? '· Native dashboard' : '· View only';
    nativeLink.hidden = !native || lastHermes?.available !== true || !target;
    if (nativeLink.hidden) nativeLink.removeAttribute('href'); else nativeLink.href = target;
    frame.title = native ? 'Original Hermes dashboard' : 'Original Hermes dashboard — game sessions';
    if (lastHermes?.available === true && target) {
      hermesMessage.hidden = true; frame.hidden = false;
      if (!frameLoaded || reload || frame.getAttribute('src') !== target) {
        frame.src = target; frameLoaded = true;
      }
    } else {
      unloadFrame();
      hermesMessage.textContent = !target ? 'The Hermes dashboard address is unavailable. Check its local port configuration.'
        : lastHermes?.message || 'The original Hermes dashboard is unavailable. Check the Hermes installation.';
      hermesMessage.hidden = false;
    }
  }
  function selectView(view, focus = false) {
    activeView = view;
    policy.hidden = view !== 'policy'; dashboard.hidden = view !== 'hermes';
    tabs.forEach((tab, index) => {
      const selected = (index === 0) === (view === 'policy');
      tab.setAttribute('aria-selected', String(selected)); tab.tabIndex = selected ? 0 : -1;
      if (focus && selected) tab.focus();
    });
    if (view === 'policy') dashboardMode.textContent = '';
    showHermes();
  }
  function showConfiguration(data) {
    const value = data?.policy;
    const available = value?.status === 'available' && value.default_deny === true;
    byId('policy-configured').hidden = !available;
    byId('policy-unverified').hidden = available;
    byId('policy-unverified').textContent = data?.mode === 'native'
      ? 'OpenShell is not enabled.'
      : value?.status === 'unsupported'
        ? 'This policy cannot be summarized. Inspect the active rules on the host.'
        : 'Active policy unavailable. Try Refresh.';
    const signature = available ? JSON.stringify(value) : '';
    if (configSignature === signature) return;
    configSignature = signature;
    const capabilities = byId('policy-capabilities');
    capabilities.replaceChildren(); byId('policy-rules').textContent = '';
    if (!available) return;
    const rules = Array.isArray(value.allowed) ? value.allowed : [];
    const allows = (method, path) => rules.some(r => r.method === method && r.path === path);
    const add = (label, scope) => {
      if (scope && !scope.length) return;
      capabilities.append(node('li', scope ? `${label} (${scope.join(', ')})` : label));
    };
    if (allows('POST', '/v1/chat/completions')) add('Model replies');
    add('Speech', [['POST', '/speech/say', 'queue'], ['POST', '/speech/cancel', 'cancel']]
      .filter(([method, path]) => allows(method, path)).map(([, , label]) => label));
    add('Speaker settings', [['GET', 'read'], ['POST', 'change']]
      .filter(([method]) => ['/audio', '/audio/outputs'].some(path => allows(method, path))).map(([, label]) => label));
    add('Status', [['/health', 'bridge'], ['/speech/health', 'speech'], ['/v1/models', 'model'], ['/observer/policy', 'policy']]
      .filter(([path]) => allows('GET', path)).map(([, label]) => label));
    if (!capabilities.children.length) add('No bridge requests allowed');
    byId('policy-fingerprint').textContent = `${value.name || 'Active policy'}\nSHA-256 ${value.fingerprint || 'unavailable'}`;
    byId('policy-rules').textContent = JSON.stringify(value, null, 2);
  }
  function eventName(event) {
    return {model: 'Model reply', speech: 'Speech', audio: 'Speaker settings', health: 'Status check', probe: 'Policy test'}[event.kind] || 'Bridge request';
  }
  function showEvents(data) {
    const events = data?.status === 'available' && Array.isArray(data.events)
      ? data.events.filter(e => e && ['GET', 'POST'].includes(e.method) && ['ALLOWED', 'DENIED', 'BLOCKED'].includes(e.action)
        && typeof e.path === 'string' && Number.isFinite(e.timestamp)).slice(-40).reverse() : [];
    const recent = events.slice(0, 6), signature = JSON.stringify(recent);
    if (eventSignature !== signature) {
      eventSignature = signature;
      const list = byId('policy-events');
      const expanded = new Set([...list.querySelectorAll('details[open]')].map(el => el.dataset.key));
      list.replaceChildren();
      for (const event of recent) {
        const denied = ['DENIED', 'BLOCKED'].includes(event.action);
        const li = node('li', undefined, 'policy-event'); li.dataset.denied = String(denied);
        const details = node('details');
        details.dataset.key = JSON.stringify([event.timestamp, event.method, event.path, event.policy, event.action]);
        details.open = expanded.has(details.dataset.key);
        const summary = node('summary');
        const when = node('time', timeLabel(event.timestamp)); when.dateTime = new Date(event.timestamp * 1000).toISOString();
        summary.append(node('span', denied ? 'Blocked' : 'Allowed', 'policy-verdict'), node('span', eventName(event), 'policy-request'), when);
        details.append(summary, node('code', `${event.method} ${event.path}\nPolicy: ${event.policy}\nDecision: ${event.action}`));
        if (event.kind === 'probe') details.append(node('p', 'Read-only test; no robot command.', 'policy-muted'));
        li.append(details); list.append(li);
      }
    }
    byId('policy-events-empty').hidden = events.length > 0;
    byId('policy-events-empty').textContent = data?.status !== 'available' ? 'Request log unavailable. Try Refresh.'
      : 'No recent requests. Play a turn or try the test above.';
    const activity = data?.activity;
    const seconds = Number.isFinite(activity?.window_seconds) ? activity.window_seconds : 0;
    byId('policy-window').textContent = data?.status === 'available' && seconds ? `Last ${Math.round(seconds / 60)} minutes` : '';
    const checks = Number.isInteger(activity?.health_checks) ? activity.health_checks : 0;
    byId('policy-routine').textContent = data?.status === 'available' && activity
      ? `${events.length > recent.length ? `Showing ${recent.length} of ${events.length} requests. ` : ''}${checks} status checks grouped.` : '';
    return events;
  }
  function showProbe(events = []) {
    if (lastPolicy?.status !== 'available') events = [];
    probeButton.disabled = lastPolicy?.mode !== 'openshell' || probePending || Date.now() < probeUntil;
    probeButton.textContent = probePending ? 'Checking…' : 'Test a blocked request';
    if (!probeEvidence) return;
    probeResult.hidden = false; probeResult.replaceChildren();
    const p = probeEvidence;
    if (p.status === 'blocked') {
      const correlated = events.some(e => e.kind === 'probe' && e.path.endsWith('/' + p.probe_id) && ['DENIED', 'BLOCKED'].includes(e.action));
      const log = correlated ? 'Confirmed in the log.' : lastPolicy?.status === 'available' ? 'Waiting for the log.' : 'Log unavailable.';
      probeResult.append(node('strong', 'Blocked by OpenShell'), node('span', `HTTP 403. ${log}`));
    } else {
      probeResult.append(node('strong', p.status === 'inactive' ? 'OpenShell is not enabled' : 'No block confirmed'),
        node('span', p.reason || 'Try the check again.'));
    }
  }
  function showPolicy(data) {
    lastPolicy = data;
    const labels = {inactive: 'Not enabled', unavailable: 'Evidence unavailable', available: 'Live evidence'};
    const status = Object.hasOwn(labels, data?.status) ? data.status : 'unavailable';
    const statusNode = byId('observer-policy-status'); statusNode.textContent = labels[status]; statusNode.dataset.state = status;
    byId('observer-policy-message').hidden = true;
    showConfiguration(data);
    const events = showEvents(data);
    const lines = status === 'available' && Array.isArray(data.lines) ? data.lines.filter(l => typeof l === 'string').slice(-40) : [];
    byId('observer-policy-lines').textContent = lines.join('\n'); byId('observer-policy-lines').hidden = !lines.length;
    const captured = timeLabel(data?.captured_at);
    byId('observer-policy-time').hidden = status !== 'available' || !captured;
    byId('observer-policy-time').textContent = captured ? `Updated ${captured}` : '';
    showProbe(events);
  }
  async function readObserver(reloadFrame = false) {
    if (!drawer.open || document.hidden || pending) return;
    const token = generation, controller = new AbortController(); pending = controller;
    const timeout = setTimeout(() => controller.abort(), 5000); refresh.disabled = true;
    try {
      const response = await fetch('/api/observer', {cache: 'no-store', signal: controller.signal});
      if (!response.ok) throw new Error('Observer unavailable');
      const data = await response.json();
      if (!drawer.open || token !== generation) return;
      showPolicy(data.openshell); lastHermes = data.hermes; showHermes(reloadFrame);
    } catch (_) {
      if (!drawer.open || token !== generation) return;
      showPolicy({status: 'unavailable', message: 'Could not refresh the observer. Try Refresh.'});
      if (!frameLoaded) { hermesMessage.textContent = 'Could not load Hermes. Try Refresh.'; hermesMessage.hidden = false; }
    } finally {
      clearTimeout(timeout); if (pending === controller) pending = null;
      if (token === generation) refresh.disabled = false;
    }
  }
  async function runProbe() {
    if (probeButton.disabled) return;
    probePending = true; probeUntil = Date.now() + 10000; probeEvidence = null;
    probeResult.hidden = false; probeResult.textContent = 'Checking the unlisted path…'; showProbe();
    const controller = new AbortController(), timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch('/api/observer/probe', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}', signal: controller.signal});
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.error === 'string' ? data.error : 'Policy check unavailable.');
      probeEvidence = {...data.probe, checked_at: Date.now() / 1000};
    } catch (error) {
      probeEvidence = {status: 'unverified', reason: error.name === 'AbortError' ? 'The check timed out. No verified denial was received.' : error.message};
    } finally {
      clearTimeout(timeout); probePending = false;
      showProbe(lastPolicy?.events || []);
      clearTimeout(probeTimer); probeTimer = setTimeout(() => showProbe(lastPolicy?.events || []), Math.max(0, probeUntil - Date.now()));
      if (drawer.open) readObserver();
    }
  }
  function open() {
    if (drawer.open) return;
    generation += 1; drawer.showModal(); document.body.classList.add('observer-visible');
    selectView(activeView); closer.focus(); readObserver(); polling = setInterval(() => readObserver(), 5000);
  }
  function stop() {
    generation += 1; clearInterval(polling); polling = null; pending?.abort(); pending = null;
    unloadFrame(); refresh.disabled = false; document.body.classList.remove('observer-visible'); opener.focus();
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => selectView(index === 0 ? 'policy' : 'hermes'));
    tab.addEventListener('keydown', event => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault(); selectView(event.key === 'Home' ? 'policy' : event.key === 'End' ? 'hermes' : index === 0 ? 'hermes' : 'policy', true);
    });
  });
  opener.addEventListener('click', open); closer.addEventListener('click', () => drawer.close());
  drawer.addEventListener('close', stop);
  drawer.addEventListener('click', event => { if (event.target === drawer && event.clientX < drawer.getBoundingClientRect().left) drawer.close(); });
  refresh.addEventListener('click', () => readObserver(true)); probeButton.addEventListener('click', runProbe);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) readObserver(); });
  frame.addEventListener('load', () => {
    try { frame.contentDocument?.addEventListener('keydown', event => {
      if (event.key === 'Escape' && drawer.open) { event.preventDefault(); drawer.close(); }
    }); } catch (_) { /* Native Hermes has its own origin and keyboard handling. */ }
  });
})();
