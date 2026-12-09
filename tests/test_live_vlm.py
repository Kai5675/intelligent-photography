"""New paid-model/live-executor combination, entirely simulated and network-blocked."""
import io
import json
import runpy
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import test_live as fixture_module
from hk_agent.adapters import CommercialModel, PairAnalyzer, ROOT
from hk_agent.core import Config, AgentFault, same_pose

DRIVER=runpy.run_path(str(ROOT/'scripts/verify-vlm-loop.py'))


def measurement(x=.2,h=.2):
    return {'current':{'subject':'red_cube','center':[x,.5],'height_ratio':h},
            'target':{'subject':'red_cube','center':[.5,.5],'height_ratio':.4},'unsupported_requirements':[]}


def response(value):
    return io.BytesIO(json.dumps({'model':'mock-model','usage':{'total_tokens':10},
        'choices':[{'finish_reason':'stop','message':{'content':json.dumps(value)}}]}).encode())


class LiveVLMTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture_module.LiveTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.agent=self.fixture.make();self.agent.config=Config(max_iterations=4)
        self.record={};self.guard=DRIVER['LiveVLMBudget'](self.record,lambda:None,'D')
        self.fixture.executor.budget=self.guard
        self.env=patch.dict('os.environ',{'DASHSCOPE_API_KEY':'mock-no-paid-api'});self.env.start();self.addCleanup(self.env.stop)
        self.model=CommercialModel(budget=5,permit_api=True,audit=self.agent.log,request_guard=self.guard)
        self.agent.analyzer=PairAnalyzer(self.model)

    def test_normal_multi_round_uses_latest_capture_and_distinct_actions(self):
        replies=[response(measurement()),response(measurement(.5)),response(measurement(.5,.4))]
        with patch('urllib.request.urlopen',side_effect=replies) as api:
            state=self.agent.run()
        self.assertEqual(state['stop_reason'],'BASIC_COMPOSITION_SATISFIED')
        self.assertEqual([a['action']['name'] for a in state['actions']],['pan','dolly'])
        self.assertEqual(api.call_count,3);self.assertEqual(self.record['budget']['actions']['D'],2)
        requests=[json.loads(line) for line in (self.fixture.root/'run/events.jsonl').read_text().splitlines()]
        reserved=[e for e in requests if e['event']=='api_request_reserved']
        self.assertNotEqual(reserved[0]['image_sha256']['current'],reserved[1]['image_sha256']['current'])
        self.assertNotIn('opencv',api.call_args_list[0].args[0].data.decode().lower())

    def test_same_composition_zero_action_and_A_gate(self):
        self.agent.config=Config(max_iterations=0)
        with patch('urllib.request.urlopen',return_value=response(measurement(.5,.4))):
            state=self.agent.run()
        state['restoration']={'ok':True}
        self.assertEqual(state['iterations'],0);self.assertTrue(DRIVER['can_continue']('A',state,0))
        state['stop_reason']='MAX_ITERATIONS'
        self.assertFalse(DRIVER['can_continue']('A',state,0))

    def test_api_budget_prevents_action_without_future_feedback(self):
        self.model.budget=1
        with patch('urllib.request.urlopen',return_value=response(measurement())) as api:
            state=self.agent.run()
        self.assertEqual(state['stop_reason'],'API_BUDGET_EXHAUSTED');self.assertEqual(state['iterations'],0)
        self.assertEqual(api.call_count,1);self.assertEqual(self.fixture.render_count,1)
        self.assertTrue(state['current']['valid'])

    def test_motion_budget_stops_after_last_feedback(self):
        self.agent.config=Config(max_iterations=1)
        with patch('urllib.request.urlopen',side_effect=[response(measurement()),response(measurement(.3))]) as api:
            state=self.agent.run()
        self.assertEqual(state['stop_reason'],'MAX_ITERATIONS');self.assertEqual(state['iterations'],1)
        self.assertEqual(api.call_count,2);self.assertTrue(state['current']['valid'])

    def test_http_error_and_illegal_json_stop_and_charge_budget(self):
        failure=HTTPError('https://example.invalid',400,'mock',{},io.BytesIO(b'{"error":{"code":"MockBadRequest"}}'))
        with patch('urllib.request.urlopen',side_effect=failure):state=self.agent.run()
        self.assertEqual(state['stop_reason'],'API_HTTP_ERROR');self.assertEqual(state['iterations'],0)
        self.assertEqual(self.record['budget']['api_requests']['D'],1)
        self.assertFalse(DRIVER['can_continue']('D',{**state,'restoration':{'ok':True}},1))

    def test_invalid_measurement_stops_without_motion(self):
        bad=measurement();bad['current']['center']=['not-a-number',.5]
        with patch('urllib.request.urlopen',return_value=response(bad)):state=self.agent.run()
        self.assertEqual(state['iterations'],0);self.assertEqual(self.model.used,1)
        self.assertNotEqual(state['stop_reason'],'BASIC_COMPOSITION_SATISFIED')

    def test_rejected_validation_does_not_spend_motion_or_future_api(self):
        with patch.object(self.fixture.tools,'validate',return_value={'ok':False,'reason':'mock boundary'}), \
             patch('urllib.request.urlopen',return_value=response(measurement())) as api:
            state=self.agent.run()
        self.assertEqual(state['stop_reason'],'ACTION_REJECTED');self.assertEqual(state['iterations'],0)
        self.assertEqual(api.call_count,1)

    def test_download_failure_after_motion_invalidates_observation(self):
        def reply(*args,**kwargs):
            self.fixture.fault='download';return response(measurement())
        with patch('urllib.request.urlopen',side_effect=reply) as api:state=self.agent.run()
        self.assertEqual(state['stop_reason'],'EXECUTION_OR_IMAGE_FAILED');self.assertEqual(state['iterations'],1)
        self.assertFalse(same_pose(self.fixture.pose,self.fixture.scene['start_pose']))
        self.assertIsNone(state['current']['image']);self.assertIsNone(state['current']['score'])
        self.assertEqual(api.call_count,1)

    def test_pose_image_mismatch_after_download_is_not_accepted(self):
        def reply(*args,**kwargs):
            self.fixture.fault='drift';return response(measurement())
        with patch('urllib.request.urlopen',side_effect=reply):state=self.agent.run()
        self.assertEqual(state['stop_reason'],'EXECUTION_OR_IMAGE_FAILED');self.assertFalse(state['current']['valid'])

    def test_aggregate_limits_and_reservation_order(self):
        record={'budget':{'api_requests':{'A':1,'D':5,'C':4}}}
        guard=DRIVER['LiveVLMBudget'](record,lambda:None,'C')
        with self.assertRaises(AgentFault):guard.reserve_api()
        with self.assertRaises(AgentFault):guard.reserve_action()
        self.assertEqual(sum(record['budget']['api_requests'].values()),10)
        record={'budget':{'api_requests':{'D':3,'C':1},'actions':{'D':4,'C':3}}}
        with self.assertRaises(AgentFault):DRIVER['LiveVLMBudget'](record,lambda:None,'C').reserve_action()
        self.assertEqual(sum(record['budget']['actions'].values()),7)

    def test_dc_retry_carries_stage_spend_without_replaying_A(self):
        prior={'status':'STOPPED_NO_RETRY','tasks':{'A':{'stop_reason':'BASIC_COMPOSITION_SATISFIED',
               'actions':0,'restoration':{'ok':True}}},'budget':{'api_requests':{'A':1,'D':2},'actions':{'D':2}}}
        spent,caps,passed=DRIVER['retry_plan'](prior)
        self.assertEqual(spent,{'api_requests':3,'actions':2});self.assertEqual(caps,{'D':[4,3]})
        record={'previous_spend':spent,'task_limits':caps,'budget':{'api_requests':{'D':4,'C':3}}}
        with self.assertRaises(AgentFault):DRIVER['LiveVLMBudget'](record,lambda:None,'C').reserve_api()
        prior['status']='RUNNING'
        with self.assertRaises(RuntimeError):DRIVER['retry_plan'](prior)

    def test_dc_retry_cannot_reset_or_exceed_original_action_ceiling(self):
        record={'previous_spend':{'api_requests':3,'actions':2},'task_limits':{'C':[3,2]},
                'budget':{'api_requests':{'D':4,'C':1},'actions':{'D':3,'C':2}}}
        with self.assertRaises(AgentFault):DRIVER['LiveVLMBudget'](record,lambda:None,'C').reserve_action()
        self.assertEqual(sum(record['budget']['actions'].values())+2,7)

    def test_cli_paid_live_requires_all_explicit_authorizations_and_cap(self):
        from hk_agent.__main__ import main
        flags=['--mode','live','--allow-api','--allow-remote','--allow-live-vlm','--api-budget','2']
        with self.assertRaises(SystemExit):main(flags)
        with patch('hk_agent.live.LiveExecutor',side_effect=RuntimeError('authorized-live')):
            with self.assertRaisesRegex(RuntimeError,'authorized-live'):
                main(flags+['--live-action-cap','1'])

    def test_post_run_opencv_can_disagree_with_vlm_stop_without_changing_state(self):
        from PIL import Image,ImageDraw
        im=Image.new('RGB',(512,512),(80,80,80));ImageDraw.Draw(im).rectangle((350,200,449,299),fill=(230,25,20));im.save(self.fixture.target)
        self.agent.output=self.fixture.root/'D';self.agent.output.mkdir()
        self.agent.config=Config(max_iterations=0)
        with patch('urllib.request.urlopen',return_value=response(measurement(.5,.4))):state=self.agent.run()
        state['restoration']={'ok':True};self.agent.persist()
        before=(self.agent.output/'result.json').read_bytes()
        events_file=self.agent.output/'events.jsonl'
        events=[json.loads(s) for s in events_file.read_text().splitlines()]
        for event in events:
            if event['event']=='capture_downloaded':event['capture']['transfer']['seconds_including_manual_auth']=0
        events_file.write_text('\n'.join(json.dumps(e) for e in events)+'\n',encoding='utf-8')
        (self.fixture.root/'experiment.json').write_text(json.dumps(self.record),encoding='utf-8')
        reference=self.fixture.root/'test-results/loop-cd-20261203';reference.mkdir(parents=True)
        (reference/'experiment.json').write_text('{"evaluation":{}}',encoding='utf-8')
        evaluator=DRIVER['evaluate']
        with patch.dict(evaluator.__globals__,{'ROOT':self.fixture.root.resolve()}), \
             patch('runpy.run_path',return_value={'write_comparisons':lambda *args:None}):
            evaluator(self.fixture.root)
        record=json.loads((self.fixture.root/'experiment.json').read_text())
        self.assertFalse(record['evaluation']['D']['vlm_stop_matches_opencv_v32'])
        self.assertEqual((self.agent.output/'result.json').read_bytes(),before)
        self.assertEqual(state['iterations'],0)


if __name__=='__main__':unittest.main()
