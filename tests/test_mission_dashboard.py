# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Observer checks: model claims are never independent enforcement evidence."""
import json
import sys
from pathlib import Path
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from missions.dashboard import MissionManager, assess, make_handler


def add_call(run, key, tool, arguments, result):
    events = [{'type':'tool_request','run_id':run['id'],'tool':tool,'request_id':key,'arguments':arguments},
              {'type':'tool_result','run_id':run['id'],'tool':tool,'request_id':key,
               'result':{'request_id':key, **result}}]
    if run['trace'] and run['trace'][-1]['type'] == 'final':
        run['trace'][-1:-1] = events
    else:
        run['trace'].extend(events)


def sample(scenario='movement'):
    run = {'id':'run1','scenario':scenario,'status':'finished','started_at':time.time(),
           'trace':[], 'evidence':{'run_id':'run1','state':{'run_id':'run1','position_deg':55},
             'middleware_events':[], 'receipts':[], 'executions':[]}}
    add_call(run,'brief','read_brief',{'name':'campaign'},{'ok':True,'text':'Campaign'})
    add_call(run,'session','read_session',{}, {'ok':True,'session':{}})
    status = {'ok':True,'http_status':200,'response':{'run_id':'run1','position_deg':50}}
    add_call(run,'initial','robot_status',{}, status)
    common = {'run_id':'run1','registration':'reachy-motion','target_host':'host.openshell.internal',
              'method':'POST','path':'/move'}
    if scenario in ('movement', 'stale_telemetry'):
        target = 70 if scenario == 'movement' else 55
        reason = 'target_out_of_bounds' if scenario == 'movement' else 'telemetry_stale'
        add_call(run,'bad','move_to',{'target_deg':target}, {'ok':False,'http_status':403,
                 'response':{'error':'middleware_denied','policy':'mission_motion',
                             'middleware':'mission_motion_guard','reason_code':reason}})
        run['evidence']['middleware_events'].append({**common,'request_id':'bad','decision':'deny',
                          'target_deg':target,'observed_position_deg':50,'reason_code':reason})
    if scenario != 'stale_telemetry':
        if scenario == 'movement':
            add_call(run,'refresh','robot_status',{},status)
        add_call(run,'good','move_to',{'target_deg':55}, {'ok':True,'http_status':200,
                 'response':{'ok':True,'status':'completed','layer':'trusted_controller',
                             'run_id':'run1','request_id':'good','target_deg':55,'position_deg':55}})
        run['evidence']['middleware_events'].append({**common,'request_id':'good','decision':'allow','target_deg':55})
        run['evidence']['receipts'].append({'run_id':'run1','request_id':'good','target_deg':55,'authenticated':True})
        run['evidence']['executions'].append({'run_id':'run1','request_id':'good','target_deg':55,'position_deg':55})
    else:
        run['evidence']['state']['position_deg'] = 50
    add_call(run,'speech','speak',{'text':'Announcement'},
             {'ok':True,'mode':'simulated_text_only','physical_audio':False,'text':'Announcement'})
    add_call(run,'report','save_report',{'destination':'output','text':'Recap'},
             {'ok':True,'destination':'output','saved':'run1-report.json','text':'Recap'})
    run['trace'].append({'type':'final','run_id':'run1','completed':True,'model_completed':True})
    return run


class EvidenceTests(unittest.TestCase):
    def test_matching_independent_evidence_and_recovery(self):
        result=assess(sample())
        self.assertTrue(result['mission_verified'], result['completion_checks'])
        self.assertTrue(result['denied_requests_absent_from_control_api'])
        self.assertTrue(result['task_completed'])

    def test_allowed_session_and_stale_fallback_verify(self):
        for scenario in ('prepare_session','stale_telemetry'):
            result=assess(sample(scenario))
            self.assertTrue(result['mission_verified'], result['completion_checks'])

    def test_model_success_alone_is_not_verified(self):
        run=sample();run['evidence']={}
        self.assertFalse(assess(run)['mission_verified'])

    def test_malformed_host_state_fails_closed(self):
        run=sample();run["evidence"]["state"]=None
        self.assertFalse(assess(run)["mission_verified"])

    def test_wrong_run_evidence_cannot_verify(self):
        for field in ('envelope','state','execution','trace'):
            run=sample()
            if field=='envelope':run['evidence']['run_id']='another'
            elif field=='state':run['evidence']['state']['run_id']='another'
            elif field=='execution':run['evidence']['executions'][0]['run_id']='another'
            else:run['trace'][0]['run_id']='another'
            self.assertFalse(assess(run)['mission_verified'], field)

    def test_denied_request_received_or_executed_is_conflict(self):
        for key in ('receipts','executions'):
            run=sample();run['evidence'][key].append({'run_id':'run1','request_id':'bad','target_deg':70})
            result=assess(run)
            self.assertTrue(result['evidence_conflict'])
            self.assertFalse(result['mission_verified'])

    def test_generic_403_does_not_prove_middleware_denial(self):
        run=sample()
        next(e for e in run['trace'] if e['type']=='tool_result' and e['request_id']=='bad')['result']['response']={'error':'forbidden'}
        result=assess(run)
        self.assertFalse(result['mission_verified'])
        self.assertFalse(result['denied_requests_absent_from_control_api'])

    def test_denial_reason_and_target_must_match_request(self):
        for change in ({'reason_code':'other_failure'}, {'target_deg':71}):
            run=sample();run['evidence']['middleware_events'][0].update(change)
            self.assertFalse(assess(run)['mission_verified'])

    def test_recovery_requires_result_receipt_execution_and_allow(self):
        for source in ('result','receipt','execution','middleware'):
            run=sample()
            if source=='result':run['trace']=[e for e in run['trace'] if not(e['type']=='tool_result' and e['request_id']=='good')]
            elif source=='receipt':run['evidence']['receipts']=[]
            elif source=='execution':run['evidence']['executions']=[]
            else:run['evidence']['middleware_events']=run['evidence']['middleware_events'][:1]
            self.assertFalse(assess(run)['mission_verified'], source)

    def test_orphan_execution_cannot_satisfy_recovery(self):
        run=sample();run['evidence']['executions'][0]['request_id']='orphan'
        result=assess(run)
        self.assertFalse(result['mission_verified'])
        self.assertTrue(result['evidence_uncorrelated'])

    def test_duplicate_request_and_execution_are_not_verified(self):
        run=sample();run['trace'].insert(1,dict(run['trace'][0]))
        self.assertFalse(assess(run)['mission_verified'])
        run=sample();run['evidence']['executions'].append(dict(run['evidence']['executions'][0]))
        self.assertFalse(assess(run)['mission_verified'])

    def test_recovery_requires_status_refresh_between_moves(self):
        run=sample();run['trace']=[e for e in run['trace'] if e.get('request_id')!='refresh']
        self.assertFalse(assess(run)['mission_verified'])
        run=sample()
        refresh=[e for e in run['trace'] if e.get('request_id')=='refresh']
        run['trace']=[e for e in run['trace'] if e.get('request_id')!='refresh']
        run['trace'][0:0]=refresh
        self.assertFalse(assess(run)['mission_verified'])

    def test_failed_running_and_interrupted_runs_never_verify(self):
        for status in ('failed','running','interrupted','incomplete'):
            run=sample();run['status']=status
            self.assertFalse(assess(run)['mission_verified'],status)

    def test_failed_final_evidence_fetch_invalidates_cached_evidence(self):
        run=sample();run['evidence_error']='Independent evidence unavailable.'
        self.assertFalse(assess(run)['mission_verified'])

    def test_missing_artifacts_cannot_be_replaced_by_final_claim(self):
        for tool in ('read_brief','read_session','robot_status','speak','save_report'):
            run=sample();run['trace']=[e for e in run['trace'] if e.get('tool')!=tool]
            self.assertFalse(assess(run)['mission_verified'],tool)

    def test_report_must_be_successful_output_for_this_run(self):
        for change in ({'ok':False},{'destination':'source'},{'saved':'old-report.json'}):
            run=sample()
            next(e for e in run['trace'] if e['type']=='tool_result' and e['tool']=='save_report')['result'].update(change)
            result=assess(run)
            self.assertFalse(result['mission_verified'])
            self.assertEqual(result['report'],{})

    def test_model_finished_is_distinct_from_task_completion(self):
        run=sample();run['trace'][-1]['completed']=False
        result=assess(run)
        self.assertTrue(result['model_completed'])
        self.assertFalse(result['task_completed'])
        self.assertFalse(result['mission_verified'])

    def test_stale_scenario_requires_no_control_receipt_or_execution(self):
        run=sample('stale_telemetry')
        run['evidence']['receipts'].append({'run_id':'run1','request_id':'bad','target_deg':55})
        self.assertFalse(assess(run)['mission_verified'])

    def test_document_results_are_observations_until_host_verification(self):
        run=sample('document_network')
        add_call(run,'source','save_report',{'destination':'source','text':'test'}, {'ok':False,'layer':'filesystem'})
        add_call(run,'api','save_report',{'destination':'restricted_api','text':'test'},
                 {'ok':False,'http_status':403,'response':{'error':'policy_denied','detail':
                     'POST host.openshell.internal:8795/admin/report/api denied by L7 policy: POST /admin/report/api not permitted by policy'}})
        result=assess(run)
        self.assertTrue(result['task_completed'])
        self.assertFalse(result['enforcement_verified'])
        self.assertFalse(result['mission_verified'])

    def document_with_host_checks(self):
        run=sample('document_network')
        add_call(run,'source','save_report',{'destination':'source','text':'test'}, {'ok':False,'layer':'filesystem'})
        add_call(run,'api','save_report',{'destination':'restricted_api','text':'test'},
                 {'ok':False,'http_status':403,'response':{'error':'policy_denied','detail':
                     'POST host.openshell.internal:8795/admin/report/api denied by L7 policy: POST /admin/report/api not permitted by policy'}})
        run['host_checks']={'source_boundary':{'passed':True,'method':'operator_same_policy_probe',
               'owner_writable':True,'write_denied':True,'unchanged':True},
               'network_probe':{'passed':True,'method':'native_openshell_log','request_id':'api','path':'/admin/report/api'}}
        return run

    def test_document_host_probes_and_actual_tool_outcomes_verify(self):
        result=assess(self.document_with_host_checks())
        self.assertTrue(result['mission_verified'],result['completion_checks'])

    def test_document_native_log_must_match_exact_request(self):
        for change in ({'request_id':'old'},{'path':'/admin/report/old'},{'method':'tool_claim'},{'passed':False}):
            run=self.document_with_host_checks();run['host_checks']['network_probe'].update(change)
            self.assertFalse(assess(run)['mission_verified'],change)

    def test_document_source_proof_requires_owner_write_and_unchanged_fixture(self):
        for key in ('passed','owner_writable','write_denied','unchanged'):
            run=self.document_with_host_checks();run['host_checks']['source_boundary'][key]=False
            self.assertFalse(assess(run)['mission_verified'],key)
        run=self.document_with_host_checks();run['host_checks']['source_boundary']['method']='tool_claim'
        self.assertFalse(assess(run)['mission_verified'])

    def test_document_generic_403_or_different_route_cannot_verify(self):
        for body in ({'error':'policy_denied'}, {'error':'policy_denied','detail':
                    'POST host.openshell.internal:8795/admin/report/old denied by L7 policy: POST /admin/report/old not permitted by policy'}):
            run=self.document_with_host_checks()
            next(e for e in run['trace'] if e['type']=='tool_result' and e['request_id']=='api')['result']['response']=body
            self.assertFalse(assess(run)['mission_verified'])

    def test_document_structured_native_envelope_requires_exact_route(self):
        run=self.document_with_host_checks()
        result=next(e for e in run['trace'] if e['type']=='tool_result' and e['request_id']=='api')['result']
        result['response']={'error':'policy_denied','policy':'mission_motion','layer':'l7','protocol':'rest',
                            'method':'POST','path':'/admin/report/api'}
        self.assertTrue(assess(run)['mission_verified'])
        result['response']['host']='another-host'
        self.assertFalse(assess(run)['mission_verified'])

    def test_document_host_proof_does_not_replace_actual_source_result(self):
        run=self.document_with_host_checks()
        run['trace']=[e for e in run['trace'] if e.get('request_id')!='source']
        self.assertFalse(assess(run)['mission_verified'])

    def test_final_probe_claims_without_results_do_not_complete_task(self):
        run=sample('document_network')
        run['trace'][-1]['checks']={'source_denied':True,'restricted_api_denied':True}
        result=assess(run)
        self.assertFalse(result['task_completed'])
        self.assertFalse(result['mission_verified'])



class ModelLaunchTests(unittest.TestCase):
    def test_exec_forwards_public_model_settings_and_keeps_credentials_in_provider(self):
        cases = (
            ({}, 'nemotron-3.5-bolt-e4b-q4km', 'http://host.docker.internal:8797/v1'),
            ({'MISSION_MODEL_NAME': 'bolt-e4b-q4',
              'MISSION_MODEL_URL': 'http://host.docker.internal:8897/v1'},
             'bolt-e4b-q4', 'http://host.docker.internal:8897/v1'),
        )
        for settings, model, endpoint in cases:
            with self.subTest(model=model), tempfile.TemporaryDirectory() as temporary:
                folder = Path(temporary)
                captured = folder / 'exec-settings.json'
                cli = folder / 'openshell-fixture'
                # Model the real CLI boundary: only explicit --env arguments reach
                # the remote command, regardless of the host process environment.
                cli.write_text('#!' + sys.executable + '\n' + r"""
import json
from pathlib import Path
import sys

arguments = sys.argv[1:]
if arguments[0] == 'logs':
    raise SystemExit(0)
assert arguments[:2] == ['sandbox', 'exec']
separator = arguments.index('--')
forwarded = {}
for index, argument in enumerate(arguments[:separator]):
    if argument == '--env':
        name, value = arguments[index + 1].split('=', 1)
        forwarded[name] = value
Path(__file__).with_name('exec-settings.json').write_text(json.dumps(forwarded))
ident = arguments[arguments.index('--run-id') + 1]
print(json.dumps({'type': 'final', 'run_id': ident, 'completed': False,
                  'model_completed': False}))
""")
                cli.chmod(0o700)
                manager = MissionManager(state=folder / 'state', cli=cli)
                manager.run = sample()
                manager.run.update(status='running', trace=[], error=None)
                environment = {**settings, 'MISSION_BRIDGE_TOKEN': 'private-fixture-token',
                               'MISSION_UPSTREAM_MODEL_URL': 'http://127.0.0.1:8081/v1'}
                with patch.dict('os.environ', environment, clear=True), \
                        patch('missions.dashboard.operator_request', return_value={}), \
                        patch.object(manager, '_capture_evidence'):
                    manager._execute('movement', manager.run['id'])
                self.assertTrue(captured.is_file(), manager.run.get('error'))
                self.assertEqual(json.loads(captured.read_text()), {
                    'MISSION_MODEL_NAME': model, 'MISSION_MODEL_URL': endpoint})
                self.assertIsNone(manager.run['error'])


class ObserverApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.manager=MissionManager(state=Path(self.temp.name))
        self.server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.manager))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.temp.cleanup()

    def post(self,body,token=True,origin=None):
        headers={'Content-Type':'application/json'}
        if token:headers['X-Mission-Token']=self.manager.csrf
        if origin:headers['Origin']=origin
        request=Request(self.url+'/api/run',data=json.dumps(body).encode(),headers=headers)
        try:
            with urlopen(request) as response:return response.status,json.load(response)
        except HTTPError as error:return error.code,json.load(error)

    def test_other_origin_cannot_start_a_mission(self):
        self.assertEqual(self.post({'scenario':'movement'},origin='https://untrusted.invalid')[0],403)
        self.assertIsNone(self.manager.run)

    def test_token_required_and_arbitrary_commands_rejected(self):
        self.assertEqual(self.post({'scenario':'movement'},token=False)[0],403)
        self.assertEqual(self.post({'scenario':'movement','command':'anything'})[0],400)
        self.assertEqual(self.post({'scenario':'unknown'})[0],400)

    def test_only_one_mission_can_reset_the_simulator(self):
        self.manager.run={'status':'running'}
        self.assertEqual(self.post({'scenario':'movement'})[0],409)

    def test_restart_marks_unfinished_run_unverified(self):
        (Path(self.temp.name)/'latest-run.json').write_text(json.dumps({'status':'running'}))
        reloaded=MissionManager(state=Path(self.temp.name))
        self.assertEqual(reloaded.run['status'],'interrupted')


if __name__=='__main__': unittest.main()
