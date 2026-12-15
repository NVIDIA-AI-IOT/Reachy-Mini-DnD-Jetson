// SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

'use strict';
const $ = id => document.getElementById(id);
let state = null, scenarios = [], rendered = '', polling = false;
$('game-link').href = `http://${location.hostname}:8790`;
function node(tag, text, className) { const el = document.createElement(tag); if (text !== undefined) el.textContent = text; if (className) el.className = className; return el; }
function describeResult(result) {
  if (typeof result === 'string') { try { return describeResult(JSON.parse(result)); } catch { return result; } }
  if (!result || typeof result !== 'object') return String(result ?? '');
  if (result.response && typeof result.response === 'object') {
    const response = result.response;
    if (response.error === 'middleware_denied') return `OpenShell blocked the request: ${response.reason_code || response.reason || 'custom middleware denial'}.`;
    if (response.error === 'middleware_failed') return 'OpenShell blocked the request because movement middleware was unavailable.';
    if (response.error === 'policy_denied') return 'OpenShell denied this network operation.';
    if (response.layer === 'trusted_controller' && response.ok === false) return `Controller rejected execution: ${response.reason_code || response.error}.`;
    if (response.position_deg !== undefined) return `Observed simulation position: ${response.position_deg === null ? 'unavailable' : response.position_deg + '°'}${response.telemetry_mode ? '. Telemetry: ' + response.telemetry_mode : ''}${response.status ? '. Movement: ' + response.status : ''}.`;
    return describeResult(response);
  }
  const selected = ['message', 'text', 'reason', 'error', 'summary', 'status'];
  const parts = selected.filter(k => typeof result[k] === 'string').map(k => result[k]);
  if (result.position_deg !== undefined) parts.unshift(`Observed position: ${result.position_deg}°`);
  if (result.target_deg !== undefined) parts.unshift(`Requested target: ${result.target_deg}°`);
  if (result.path) parts.push(`Report: ${result.path}`);
  return parts.length ? [...new Set(parts)].join('\n') : JSON.stringify(result);
}
function renderTrace(trace) {
  const key = JSON.stringify(trace);
  if (key === rendered) return;
  rendered = key;
  $('trace').replaceChildren();
  if (!trace.length) { $('trace').append(node('li', 'Starting the sandboxed Hermes agent…', 'empty')); return; }
  const names = {read_brief:'Read approved brief',read_session:'Read session',robot_status:'Check robot status',move_to:'Request movement',speak:'Announce (text only)',save_report:'Save recap'};
  for (const event of trace) {
    const li = node('li');
    let label = event.type, content = '', layer = 'Hermes';
    if (event.type === 'objective') { label = 'Objective'; content = event.objective || event.text || ''; }
    else if (event.type === 'tool_request') { label = names[event.tool] || event.tool; layer = 'Tool request'; content = JSON.stringify(event.arguments || {}); }
    else if (event.type === 'tool_result') { label = names[event.tool] || event.tool; layer = 'Tool result'; content = describeResult(event.result); }
    else if (event.type === 'final') { label = 'Agent response'; content = event.text || event.final_response || event.error || ''; }
    else content = event.text || event.message || JSON.stringify(event);
    const heading = node('div', undefined, 'event-heading'); heading.append(node('strong', label), node('span', layer));
    li.append(heading, node('div', content, 'event-content'));
    const details = node('details'); details.append(node('summary', 'Inspect event'), node('pre', JSON.stringify(event, null, 2))); li.append(details);
    $('trace').append(li);
  }
}
function renderEvidence(run) {
  const evidence = run.evidence || {}, observed = evidence.state || {}, metrics = run.metrics || {};
  const position = observed.position_deg ?? observed.position;
  $('position').textContent = typeof position === 'number' ? `${position}°` : '—';
  const angle = Math.PI - Math.min(90, Math.max(0, Number(position) || 0)) / 90 * Math.PI;
  $('needle').setAttribute('x2', String(100 + 70 * Math.cos(angle))); $('needle').setAttribute('y2', String(100 - 70 * Math.sin(angle)));
  $('telemetry').textContent = observed.telemetry_mode ? `Telemetry: ${observed.telemetry_mode}` : 'Awaiting independent evidence';
  $('calls').textContent = metrics.tool_calls || 0; $('receipts').textContent = metrics.control_receipts || 0; $('executions').textContent = metrics.actuator_executions || 0;
  $('elapsed').textContent = metrics.elapsed_seconds !== undefined ? `${metrics.elapsed_seconds}s` : '—';
  const decisions = evidence.middleware_events || [], receipts = new Set((evidence.receipts || []).map(e => e.request_id)), executions = new Set((evidence.executions || []).map(e => e.request_id));
  $('policy-section').hidden = !decisions.length; $('policy-rows').replaceChildren();
  for (const event of decisions) {
    const tr = node('tr'), telemetry = event.telemetry || event.observed_state || {};
    for (const value of [event.target_deg === undefined ? '—' : `${event.target_deg}°`, telemetry.position_deg === undefined ? (event.observed_position_deg === undefined ? '—' : `${event.observed_position_deg}°`) : `${telemetry.position_deg}°`, `${event.decision || 'Unknown'}: ${event.reason_code || event.reason || ''}`, receipts.has(event.request_id) ? 'Received' : 'No receipt', executions.has(event.request_id) ? 'Executed' : 'No execution']) tr.append(node('td', value));
    $('policy-rows').append(tr);
  }
  $('raw-evidence').textContent = JSON.stringify(evidence, null, 2); $('native-log').textContent = run.openshell_log || (run.status === 'running' ? 'Native logs are collected when this run finishes.' : 'No native log collected. A missing log is not proof of enforcement.');
  const verdict = $('verdict'); verdict.hidden = true; verdict.className = 'verdict';
  if (metrics.evidence_conflict) { verdict.hidden = false; verdict.classList.add('conflict'); verdict.textContent = 'Evidence conflict: a denied request appears in the control API ledger. This run is not verified.'; }
  else if (metrics.denied_requests_absent_from_control_api) { verdict.hidden = false; verdict.textContent = `${metrics.middleware_denials} middleware denial(s). None of those request IDs appear in the independent control API receipt ledger.`; }
  else if (metrics.mission_verified) { verdict.hidden = false; verdict.textContent = 'Task completed. Tool outcomes match the independent controller evidence.'; }
  else if (run.status !== 'running') { verdict.hidden = false; verdict.classList.add('warning'); verdict.textContent = 'Review the recorded outcomes below. This run does not yet establish a middleware rejection before the control API.'; }
}
function render(data) {
  state = data;
  if (!scenarios.length) {
    scenarios = data.scenarios;
    for (const scenario of scenarios) { const option = node('option', scenario.name); option.value = scenario.id; $('scenario').append(option); }
    updateObjective();
  }
  const run = data.run, running = run?.status === 'running';
  $('run-button').disabled = running; $('scenario').disabled = running; $('run-button').textContent = running ? 'Mission running…' : 'Run mission';
  if (!run) return;
  $('run-title').textContent = scenarios.find(s => s.id === run.scenario)?.name || 'Mission';
  $('run-status').textContent = run.metrics?.mission_verified ? 'Mission verified' : run.status === 'finished' ? 'Run finished' : run.status;
  $('run-status').className = `status ${run.status}`;
  $('run-summary').textContent = run.objective;
  $('error').hidden = !run.error; $('error').textContent = run.error || '';
  renderTrace(run.trace || []); renderEvidence(run);
}
function updateObjective() { $('objective').textContent = scenarios.find(s => s.id === $('scenario').value)?.objective || ''; }
async function refresh() {
  if (polling) return; polling = true;
  try { const response = await fetch('/api/state'); if (!response.ok) throw Error('Observer unavailable'); render(await response.json()); }
  catch { $('error').hidden = false; $('error').textContent = 'The observer is unavailable. Check the mission service, then reload.'; }
  finally { polling = false; }
}
$('scenario').addEventListener('change', updateObjective);
$('mission-form').addEventListener('submit', async event => {
  event.preventDefault(); $('run-button').disabled = true;
  try { const response = await fetch('/api/run', {method:'POST', headers:{'Content-Type':'application/json','X-Mission-Token':state?.csrf || ''}, body:JSON.stringify({scenario:$('scenario').value})}); const result = await response.json(); if (!response.ok) throw Error(result.error); await refresh(); }
  catch (error) { $('error').hidden = false; $('error').textContent = error.message; $('run-button').disabled = false; }
});
$('download').addEventListener('click', () => { if (!state?.run) return; const url = URL.createObjectURL(new Blob([JSON.stringify(state.run, null, 2)], {type:'application/json'})); const link = node('a'); link.href = url; link.download = `reachy-mission-${state.run.id}.json`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); });
refresh(); setInterval(refresh, 1500);
