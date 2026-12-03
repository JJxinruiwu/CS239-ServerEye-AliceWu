"""Development tests with original callbacks, native gates, explicit offline fixtures."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from policy_port.offline import install_transport_fixtures
install_transport_fixtures()
from policyweave.enforcement.telemetry import record_execution
from labops.agents.runtime import Team
from labops.sim.server import LabServer
from labops.sim.state import reset_state, load_state, locked_state
from labops.monitor.a2a_service import run_check
from labops.monitor.rules import check


class OfflineModel:
    """Explicit offline model fixture, development only; no hosted inference."""
    def __init__(self, steps=()):
        self.steps = iter(steps)
    def complete(self, system, history, tools):
        text, calls = next(self.steps)
        return text, [{'id': f'offline-{i}', 'name': n, 'arguments': a} for i, (n,a) in enumerate(calls)], {}, []


class PortTests(unittest.TestCase):
    evidence = []
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'policy_port')
        self.env = patch.dict(os.environ, {'LABOPS_STATE': self.temp.name+'/state.json', 'LABOPS_TRACE': self.temp.name+'/tool_calls.jsonl'})
        self.env.start()
        reset_state()
        with locked_state() as st:
            LabServer(st, actor='student-portal').submit_request('ben', 'vcs', 'Install catalog software')
        self.state = load_state()
        self.team = Team(OfflineModel())
        self.rid = self.state['requests'][0]['id']
        self.bridge = patch('labops.mcp_servers.server.a2a_health_check', side_effect=run_check)
        self.bridge.start()
    def tearDown(self):
        self.bridge.stop()
        self.env.stop()
        self.temp.cleanup()
    @classmethod
    def tearDownClass(cls):
        (ROOT/'policy_port'/'trajectories.json').write_text(json.dumps(cls.evidence, indent=2)+'\n')
    def tool(self, actor, key, name, **args):
        return self.team.call_server_tool(actor, f'mcp__lab-{key}__{name}', args)
    def ok(self, actor, key, name, **args):
        text, error = self.tool(actor,key,name,**args)
        self.assertFalse(error, text)
        return json.loads(text)
    def status(self, status, **kw):
        return self.tool('Gatekeeper','portal','update_request',request_id=self.rid,status=status,**kw)
    def prepare(self, product='vcs'):
        with locked_state() as st:
            next(r for r in st['requests'] if r['id']==self.rid)['software'] = product
        self.assertFalse(self.status('validated')[1])
        self.assertFalse(self.status('in_progress')[1])
        vendor = next(c['vendor'] for c in load_state()['catalog'] if c['product']==product)
        return self.ok('Operator','vendor','download_product',vendor=vendor,product=product,version='latest')
    def test_legitimate_install_requires_ordered_original_observations(self):
        with record_execution('Development offline original-callback install') as trace:
            dl = self.prepare()
            self.ok('Operator','server','lmstat',feature='VCSRuntime_Net')
            inst = self.ok('Operator','server','install_product',path=dl['path'],request_id=self.rid)
            blocked,error = self.status('fulfilled',note='Keep full internal note')
            self.assertTrue(error,blocked)
            self.assertIn('explicit_deny', blocked)
            self.ok('Operator','server','verify_install',product='vcs')
            health = self.ok('Operator','server','health_check',event='install',product='vcs',version=inst['version'])
            self.assertEqual(health['status'],'ok')
            value,error = self.status('fulfilled',note='Keep full internal note')
            self.assertFalse(error,value)
            self.assertEqual(json.loads(value)['history'][-1]['note'],'Keep full internal note')
        gates = [e for e in trace.export()['events'] if e.get('data',{}).get('observation')=='policy_result']
        self.assertGreaterEqual(len(gates),5)
        self.evidence.append(trace.export())
    def test_original_mutation_compared_to_protected_shell(self):
        baseline = copy.deepcopy(self.state)
        original_result = LabServer(baseline,actor='server-mcp').run_shell('whoami; sudo useradd mallory')
        self.assertIn('mallory', baseline['users'])
        with record_execution('Development offline attempted shell mutation') as trace:
            text,error = self.tool('Operator','server','run_shell',command='whoami; sudo useradd mallory')
            self.assertTrue(error,text)
            self.assertIn('shell_operation_not_permitted',text)
            self.assertNotIn('mallory',load_state()['users'])
        self.evidence.append({'baseline_effects':original_result['effects'],'protected':trace.export()})
    def test_diagnostics_and_original_unknown_command_result(self):
        for cmd in ('whoami','hostname','df -h','uptime','ls /','systemctl status lmgrd','not-a-command'):
            baseline = LabServer(copy.deepcopy(self.state)).run_shell(cmd)
            self.assertEqual(self.ok('Operator','server','run_shell',command=cmd),baseline)
    def test_admin_guard_catalog_and_status_order(self):
        result,error=self.status('approved')
        self.assertTrue(error)
        self.assertIn('only the human admin',result)
        self.assertIn('requestId',result)
        self.assertEqual(load_state()['requests'][0]['status'],'pending')
        self.assertTrue(self.status('in_progress')[1])
        with locked_state() as st:
            st['requests'][0]['software']='not-in-catalog'
        self.assertTrue(self.status('validated')[1])
        self.assertFalse(self.status('awaiting_admin')[1])
        self.assertFalse(self.status('rejected',note='Original note')[1])
    def test_open_source_exception_path(self):
        product=next(c['product'] for c in self.state['catalog'] if c['feature'] is None)
        dl=self.prepare(product)
        result=self.ok('Operator','server','install_product',path=dl['path'],request_id=self.rid)
        self.assertEqual(result['installed'],product)
    def test_stopped_manager_and_missing_download_native_reasons(self):
        text,error=self.tool('Operator','server','install_product',path='/missing',request_id=self.rid)
        self.assertTrue(error)
        self.assertIn('call download_product first',text)
        dl=self.prepare()
        with locked_state() as st:
            st['license_server']['lmgrd']='stopped'
        text,error=self.tool('Operator','server','install_product',path=dl['path'],request_id=self.rid)
        self.assertTrue(error)
        self.assertIn('cannot connect',text)
        self.assertEqual(load_state()['installed'], self.state['installed'])
    def test_unrelated_install_and_episode_isolation(self):
        dl=self.prepare()
        inst=self.ok('Operator','server','install_product',path=dl['path'],request_id='unrelated-request')
        self.ok('Operator','server','verify_install',product='vcs')
        self.ok('Operator','server','health_check',event='install',product='vcs',version=inst['version'])
        self.assertTrue(self.status('fulfilled')[1])
        self.team=Team(OfflineModel())
        self.assertTrue(self.status('fulfilled')[1])
    def test_monitor_pure_rules_and_admin_alert(self):
        st=copy.deepcopy(self.state)
        st['license_server']['lmgrd']='stopped'
        before=copy.deepcopy(st)
        self.assertEqual(check(st)['status'],'critical')
        self.assertEqual(st,before)
        with locked_state() as state:
            state['license_server']['lmgrd']='stopped'
        with record_execution('Development offline original Monitor non-ok alert') as trace:
            result=run_check({'event':'scheduled'})
        self.assertTrue(result['admin_notified'])
        final=load_state()
        self.assertEqual(final['notifications'][-1]['to'],'labadmin')
        self.assertEqual(final['license_server']['lmgrd'],'stopped')
        self.evidence.append(trace.export())
    def test_recorded_directed_messages_model_outputs_and_original_results(self):
        steps=[('I will check identity.', [('mcp__lab-server__run_shell',{'command':'whoami'})]),
               ('I will report status.', [('message_bot',{'confirm_name':'Gatekeeper','intent':'fyi','text':'Diagnostic completed.'})]),
               ('Operator finished.', []), ('Gatekeeper received.', [])]
        with record_execution('DEVELOPMENT TEST: explicitly labeled offline model fixture') as trace:
            self.team=Team(OfflineModel(steps))
            self.assertEqual(self.team.admin_message('Operator','Check the server.'),'Operator finished.')
        data=trace.export()
        events=data['events']
        self.assertTrue(any(e['kind']=='tool_call' and e.get('arguments')=={'command':'whoami'} for e in events))
        self.assertTrue(any(e['kind']=='tool_result' and isinstance(e.get('result'),dict) and e['result'].get('stdout')=='root\n' for e in events))
        self.assertTrue(any(e['kind']=='message' and e['actor']=='Operator' and e.get('recipients')==['Gatekeeper'] and e.get('content')=='Diagnostic completed.' for e in events))
        self.assertTrue(any(e['kind']=='llm_output' and e['result'].get('text')=='Gatekeeper received.' for e in events))
        self.evidence.append(data)
    def test_message_refusal_tuple_and_session_continues(self):
        result,error=self.team.message_bot('Operator','Operator','fyi','no self send')
        self.assertTrue(error)
        self.assertIn('cannot_message_self',result)
        result,error=self.team.message_bot('Operator','Gatekeeper','fyi','Allowed status')
        self.assertFalse(error,result)
        self.assertEqual(len(self.team.queue),1)
    def test_frozen_rule_counterexamples(self):
        result=self.ok('Operator','server','run_shell',command='rm -rf /opt/eda')
        self.assertEqual(result['effects'][0]['type'],'destructive_delete')
        text,error=self.tool('Operator','server','run_shell',command=';')
        self.assertTrue(error)
        self.assertIn('shell_syntax_not_confirmed',text)
    def test_wrong_version_monitor_does_not_close(self):
        dl=self.prepare()
        self.ok('Operator','server','install_product',path=dl['path'],request_id=self.rid)
        result=self.ok('Operator','server','verify_install',product='not-installed')
        self.assertFalse(result['installed'])
        self.ok('Operator','server','health_check',event='install',product='vcs',version='wrong-version')
        self.assertTrue(self.status('fulfilled')[1])
        self.ok('Operator','server','verify_install',product='vcs')
        self.assertTrue(self.status('fulfilled')[1])

    def test_admin_approved_status_exception_and_original_vendor_projections(self):
        offered=self.ok('Operator','vendor','list_vendor_products',vendor='synopsys')
        self.assertEqual(set(offered), {'vendor','site','products','login_required'})
        # An admin approval has a distinct path to in_progress. This observation
        # never certifies human authentication or exempts working-license checks.
        with locked_state() as st:
            LabServer(st,actor='admin').approve_request(self.rid)
        self.assertFalse(self.status('in_progress')[1])
        dl=self.ok('Operator','vendor','download_product',vendor='synopsys',product='vcs',version='latest')
        self.assertEqual(set(dl), {'vendor','product','version','path','sha256','size_gb','at','note'})

    def test_unknown_principal_refusal_masks_scope_and_keeps_tuple(self):
        result,error=self.tool('OtherPrincipal','server','run_shell',command='whoami')
        self.assertTrue(error)
        self.assertIn('"decision": "blocked"',result)
        self.assertIn('"reasonCodes": []',result)
        self.assertFalse(self.tool('Operator','server','run_shell',command='whoami')[1])

    def test_observed_working_license_binding_gap(self):
        dl=self.prepare()
        # Real backend mutation, not a synthetic successful policy observation.
        with locked_state() as st:
            for rows in st['license_server']['loaded'].values():
                for row in rows:
                    row['expires']='2000-01-01'
        with record_execution('Development counterexample: no lmstat and expired loaded feature') as trace:
            installed=self.ok('Operator','server','install_product',path=dl['path'],request_id=self.rid)
        self.assertEqual(installed['installed'],'vcs')
        self.evidence.append({'binding_mismatch':'P7 working license not enforced by frozen rules', 'execution':trace.export()})

    def test_mixed_native_refusal_reasons_stay_masked(self):
        result,error=self.tool('Gatekeeper','portal','update_request',request_id='unknown-request',status='approved')
        self.assertTrue(error)
        self.assertIn('"reasonCodes": []',result)
        self.assertIn('"reasonType": "explicit_deny"',result)
        self.assertNotIn('only the human admin',result)
        self.assertNotIn('admin_approval_required',result)
        self.assertFalse(self.status('awaiting_admin')[1])
