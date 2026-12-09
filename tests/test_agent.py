"""Offline regression only. A global socket guard forbids accidental networking."""

from copy import deepcopy
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from hk_agent.adapters import (ROOT, CommercialModel, FixtureModel, ImageStore,
                               LMHTools, MockExecutor, PairAnalyzer, load_scene)
from hk_agent.core import Agent, AgentFault, Config, same_pose

A = ROOT/'test-results/camera-b4190914bef5/view-a.png'
B = A.with_name('view-b.png')
NETWORK_GUARD = patch.object(socket, 'socket', side_effect=AssertionError('Networking forbidden in offline tests'))


def setUpModule():
    NETWORK_GUARD.start()


def tearDownModule():
    NETWORK_GUARD.stop()


class Responses:
    def __init__(self, values):
        self.values = iter(values)

    def compare(self, *args):
        value = next(self.values)
        if isinstance(value, Exception):
            raise value
        return deepcopy(value)


def measured(current=(.2, .3), target=(.8, .3), height=.2, target_height=.2):
    return {'current': {'subject': 'red_cube', 'center': list(current), 'height_ratio': height},
            'target': {'subject': 'red_cube', 'center': list(target), 'height_ratio': target_height},
            'source': 'explicit_test_fixture_not_vlm', 'unsupported_requirements': []}


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.tools = LMHTools()
        self.scene = load_scene('simple_near_001', {'simple_near_001': ROOT/'lmh/scenes/simple/scene.json'})

    def make(self, responses=None, outcomes=None, initial=A, target=B, config=None, executor=None):
        self.executor = executor or MockExecutor(self.tools, self.scene['start_pose'], initial, outcomes if outcomes is not None else [{'frame': B}]*10)
        model = FixtureModel() if responses is None else Responses(responses)
        self.agent = Agent(tools=self.tools, analyzer=PairAnalyzer(model), executor=self.executor,
                           images=ImageStore(self.output/'frames'), scene=self.scene, case_id='simple_near_001',
                           subject='red_cube', target=target, output=self.output, config=config)
        return self.agent

    def test_normal_loop_uses_original_lmh_step(self):
        state = self.make().run()
        self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')
        self.assertEqual(state['iterations'], 1)
        self.assertEqual(state['current']['score'], 1)
        self.assertEqual(state['actions'][0]['action']['name'], 'pan')
        self.assertEqual(state['best']['capture_id'], state['current']['capture_id'])
        self.assertIn('render_image', [x['tool'] for x in self.executor.trace])
        self.assertFalse(state['photographic_success_verified'])
        self.assertIn('HISTORICAL', state['current']['image']['source'])

    def test_same_offcenter_image_does_not_move(self):
        state = self.make(initial=A, target=A).run()
        self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')
        self.assertEqual(state['iterations'], 0)
        self.assertLess(state['current']['composition']['center'][0], .4)
        self.assertFalse(self.executor.trace)

    def test_explicit_offcenter_observation_drives_direction(self):
        state = self.make(responses=[measured(current=(.1,.3), target=(.3,.3)), measured(current=(.3,.3), target=(.3,.3))]).run()
        self.assertEqual(state['actions'][0]['action']['value'], 5)
        self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')

    def test_invalid_model_values_do_not_execute(self):
        for bad in (float('nan'), float('inf'), True, '0.3', -1, 2):
            with self.subTest(bad=bad):
                response = measured()
                response['current']['center'][0] = bad
                agent = self.make(responses=[response])
                state = agent.run()
                self.assertEqual(state['stop_reason'], 'INVALID_INPUT')
                self.assertEqual(state['iterations'], 0)
                self.assertFalse(self.executor.trace)

    def test_missing_current_not_replaced_by_center_default(self):
        response = measured()
        del response['current']
        state = self.make(responses=[response]).run()
        self.assertEqual(state['stop_reason'], 'INVALID_MODEL_OUTPUT')

    def test_no_actions_is_not_success(self):
        with patch.object(self.tools, 'goal_to_actions', return_value={'status':'satisfied','actions':[],'reason':''}):
            state = self.make(responses=[measured()]).run()
        self.assertEqual(state['stop_reason'], 'TRANSLATOR_NO_ACTION')
        self.assertFalse(state['photographic_success_verified'])

    def test_converter_and_host_share_configured_goal_threshold(self):
        state = self.make(responses=[measured(current=(.3,.3), target=(.33,.3)), measured(current=(.33,.3),target=(.33,.3))], config=Config(center_tol=.01)).run()
        self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')
        self.assertEqual(state['iterations'],1)
        self.assertEqual(state['actions'][0]['action']['value'],1.35)

    def test_boundary_epsilon_avoids_spurious_motion(self):
        for delta in (.02, .02+5e-10):
            with self.subTest(delta=delta):
                state = self.make(responses=[measured(current=(.5,.3), target=(.5+delta,.3))]).run()
                self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')
                self.assertEqual(state['iterations'], 0)
                self.assertFalse(self.executor.trace)

    def test_adapter_deadzone_delegates_remaining_dolly_to_lmh(self):
        goal = {'target_center':[.52+5e-10,.5], 'target_height_ratio':.8}
        original = deepcopy(goal)
        result = self.tools.goal_to_actions(goal, [.5,.5], .2, max_actions=1, explain=True)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['actions'][0]['name'], 'dolly')
        self.assertEqual(goal, original)
        result = self.tools.goal_to_actions({'target_center':[.52+2e-9,.5], 'target_height_ratio':.5}, [.5,.5], .5)
        self.assertEqual(result['actions'][0]['name'], 'pan')

    def test_positive_integer_budget_is_checked_before_lmh(self):
        goal = {'target_center':[.8,.3], 'target_height_ratio':.2}
        for value in (0,-1,True,1.5,1.0,'2',None,float('inf')):
            with self.subTest(value=value), patch.dict(self.tools.ns, {'goal_to_actions':lambda *a,**k: self.fail('Invalid budget reached LMH')}):
                result = self.tools.goal_to_actions(goal, [.2,.3], .2, max_actions=value)
                self.assertEqual(result['status'], 'invalid')
        self.assertEqual(self.tools.goal_to_actions(goal, [.2,.3], .2, max_actions=1)['status'], 'ok')

    def test_adapter_refuses_missing_and_invalid_observations(self):
        goal = {'target_center':[.8,.3], 'target_height_ratio':.2}
        for center,height in [(None,None),([.2],.2),([.2,.3,.4],.2),([True,.3],.2),(['0.2',.3],.2),([float('nan'),.3],.2),([.2,.3],float('inf'))]:
            with self.subTest(center=center,height=height):
                self.assertEqual(self.tools.goal_to_actions(goal,center,height)['status'], 'invalid')

    def test_case_id_is_passed_to_tools_and_run_id_is_only_logged(self):
        agent = self.make()
        with patch.object(self.executor, 'step', wraps=self.executor.step) as step:
            state = agent.run()
            self.assertEqual(step.call_args.args[1], 'simple_near_001')
        self.assertNotEqual(state['case_id'], state['run_id'])
        events = [json.loads(x) for x in (self.output/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertTrue(all(e['case_id']=='simple_near_001' and e['run_id']==state['run_id'] for e in events))

    def test_explained_invalid_and_unsupported_are_not_executable(self):
        for status, reason in [('invalid','TRANSLATOR_INVALID_INPUT'), ('unsupported','UNSUPPORTED_REQUIREMENT')]:
            with self.subTest(status=status), patch.object(self.tools, 'goal_to_actions', return_value={'status':status,'actions':[],'reason':'delivery test'}):
                state = self.make(responses=[measured()]).run()
                self.assertEqual(state['stop_reason'], reason)
                self.assertEqual(state['iterations'], 0)
                self.assertFalse(self.executor.trace)

    def test_illegal_action_and_stop_never_reach_executor(self):
        for action in ({'name':'stop'}, {'name':'pan','value':30,'unit':'degree'}, {'name':'truck','value':1}, {'name':'pan','value':float('nan'),'unit':'degree'}):
            with self.subTest(action=action), patch.object(self.tools, 'goal_to_actions', return_value={'status':'ok','actions':[action],'reason':''}):
                state = self.make(responses=[measured()]).run()
                self.assertIn(state['stop_reason'], ('INVALID_ACTION','INVALID_INPUT','ACTION_REJECTED'))
                self.assertFalse(self.executor.trace)

    def test_validate_uses_current_pose_not_scene_initial_pose(self):
        agent = self.make(responses=[measured()])
        self.executor.pose = {'location': [9.9, -6, 4], 'rotation': [0,0,0]}
        action = {'name':'truck','value':.5,'unit':'scene_unit'}
        with patch.object(self.tools, 'goal_to_actions', return_value={'status':'ok','actions':[action],'reason':''}):
            state = agent.run()
        self.assertEqual(state['stop_reason'], 'ACTION_REJECTED')
        self.assertEqual(self.scene['start_pose']['location'][0], 7.3589)
        self.assertFalse(self.executor.trace)

    def test_explicit_obstacle_check_remains_enabled(self):
        agent = self.make(responses=[measured()])
        self.executor.pose = {'location':[.5,2,1], 'rotation':[0,0,0]}
        with patch.object(self.tools, 'goal_to_actions', return_value={'status':'ok','actions':[{'name':'truck','value':2,'unit':'scene_unit'}],'reason':''}):
            state = agent.run()
        self.assertEqual(state['stop_reason'], 'ACTION_REJECTED')

    def test_step_error_with_changed_pose_invalidates_frame_and_score(self):
        state = self.make(responses=[measured()], outcomes=[{'error':'render failed'}]).run()
        self.assertEqual(state['stop_reason'], 'EXECUTION_OR_IMAGE_FAILED')
        self.assertFalse(state['current']['valid'])
        self.assertIsNone(state['current']['image'])
        self.assertIsNone(state['current']['score'])
        self.assertFalse(same_pose(state['current']['pose'], self.scene['start_pose']))
        self.assertTrue(state['best']['valid'])
        self.assertEqual(len([x for x in self.executor.trace if x['tool']=='render_image']), 1)

    def test_step_error_with_unknown_pose_stops_without_retry(self):
        state = self.make(responses=[measured()], outcomes=[{'error':'render failed', 'pose_read_error':True}]).run()
        self.assertEqual(state['stop_reason'], 'POSE_UNKNOWN')
        self.assertIsNone(state['current']['pose'])
        self.assertEqual(state['iterations'], 1)

    def test_missing_image_after_step_invalidates_state(self):
        state = self.make(responses=[measured()], outcomes=[{'frame':self.output/'missing.png'}]).run()
        self.assertEqual(state['stop_reason'], 'EXECUTION_OR_IMAGE_FAILED')
        self.assertIsNone(state['current']['score'])

    def test_pose_image_mismatch_stops(self):
        self.make(responses=[measured()])
        original = self.executor.step
        def mismatch(*args):
            reply = original(*args)
            reply['pose']['location'][0] += 1
            return reply
        self.executor.step = mismatch
        state = self.agent.run()
        self.assertEqual(state['stop_reason'], 'EXECUTION_OR_IMAGE_FAILED')
        self.assertFalse(state['current']['valid'])

    def test_no_improvement_stops_and_preserves_best_snapshot(self):
        state = self.make(responses=[measured()]*6, outcomes=[{'frame':A}]*5, config=Config(patience=2)).run()
        self.assertEqual(state['stop_reason'], 'NO_IMPROVEMENT')
        self.assertEqual(state['iterations'], 2)
        self.assertEqual(state['best']['capture_id'], 'mock-0')
        self.assertEqual(state['best']['pose'], self.scene['start_pose'])
        self.assertEqual(state['best']['image']['capture_id'], 'mock-0')

    def test_best_is_not_overwritten_by_later_worse_view(self):
        state = self.make(responses=[measured()]*4, outcomes=[{'frame':B},{'frame':A}], config=Config(max_iterations=2)).run()
        self.assertEqual(state['stop_reason'], 'MAX_ITERATIONS')
        self.assertEqual(state['best']['score'], 1)
        self.assertLess(state['current']['score'], 1)
        self.assertEqual(state['best']['capture_id'], 'mock-1')
        self.assertEqual(state['best']['image']['capture_id'], 'mock-1')
        self.assertNotEqual(state['best']['pose'], state['current']['pose'])

    def test_score_one_is_not_success_without_composition_match(self):
        state = self.make(responses=[measured()], initial=B, target=B, config=Config(max_iterations=0)).run()
        self.assertEqual(state['current']['score'], 1)
        self.assertEqual(state['stop_reason'], 'MAX_ITERATIONS')

    def test_preview_error_restores_and_is_read_back(self):
        agent = self.make(responses=[measured()], config=Config(max_iterations=0), outcomes=[{'error':'preview render failed'}])
        agent.run()
        before = deepcopy(agent.state['current'])
        agent.preview_checked({'name':'pan','value':5,'unit':'degree'})
        self.assertEqual(agent.state['stop_reason'], 'PREVIEW_FAILED_RESTORED')
        self.assertEqual(agent.state['current'], before)
        self.assertTrue(same_pose(self.executor.read_pose(), before['pose']))

    def test_preview_failure_not_restored_invalidates_observation(self):
        agent = self.make(responses=[measured()], config=Config(max_iterations=0))
        agent.run()
        def broken_preview(*args):
            self.executor.pose['location'][0] += .2
            raise RuntimeError('preview did not restore')
        self.executor.preview = broken_preview
        agent.preview_checked({'name':'pan','value':5,'unit':'degree'})
        self.assertEqual(agent.state['stop_reason'], 'PREVIEW_NOT_RESTORED')
        self.assertIsNone(agent.state['current']['image'])

    def test_unsupported_modes_and_requests_do_not_execute(self):
        for cfg, reason in [(Config(route='scripted'),'SCRIPTED_NOT_IMPLEMENTED'), (Config(requirements=('view_angle',)),'UNSUPPORTED_REQUIREMENT')]:
            state = self.make(config=cfg).run()
            self.assertEqual(state['stop_reason'], reason)
            self.assertFalse(self.executor.trace)

    def test_model_timeout_does_not_move_camera(self):
        state = self.make(responses=[TimeoutError('model timeout')]).run()
        self.assertEqual(state['stop_reason'], 'ANALYSIS_FAILED')
        self.assertFalse(self.executor.trace)

    def test_real_model_adapter_http_failure_stops_agent_before_motion(self):
        agent = self.make()
        with patch.dict('os.environ', {'DASHSCOPE_API_KEY':'test-only-placeholder-not-a-real-key'}):
            client = CommercialModel(budget=2, permit_api=True, audit=agent.log)
            agent.analyzer = PairAnalyzer(client)
            failure = HTTPError('https://example.invalid',400,'Bad Request',{},io.BytesIO(b'{"error":{"code":"MockBadRequest","message":"mock rejection"}}'))
            with patch('urllib.request.urlopen', side_effect=failure) as call:
                state = agent.run()
                self.assertEqual(call.call_count, 1)
        self.assertEqual(state['stop_reason'], 'API_HTTP_ERROR')
        self.assertEqual(client.used, 1)
        self.assertEqual(state['iterations'], 0)
        self.assertEqual(state['actions'], [])
        self.assertTrue(state['current']['valid'])
        self.assertIsNone(state['current']['composition'])
        self.assertFalse(self.executor.trace)
        events = [json.loads(x) for x in (self.output/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual(next(e['http_status'] for e in events if e['event']=='api_error'), 400)

    def test_camera_drift_after_analysis_invalidates_old_image(self):
        agent = self.make(responses=[measured()])
        analyze = agent.analyzer.analyze
        def drift(*args):
            output = analyze(*args)
            self.executor.pose['location'][0] += .1
            return output
        agent.analyzer.analyze = drift
        state = agent.run()
        self.assertEqual(state['stop_reason'], 'POSE_CHANGED_BEFORE_ACTION')
        self.assertIsNone(state['current']['image'])
        self.assertEqual(state['iterations'], 0)

    def test_height_only_task_does_not_request_unwanted_pan(self):
        first = measured(height=.2, target_height=.5)
        second = measured(height=.5, target_height=.5)
        state = self.make(responses=[first, second], config=Config(requirements=('height_ratio',))).run()
        self.assertEqual(state['actions'][0]['action']['name'], 'dolly')
        self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')

    def test_preview_readback_unknown_invalidates_state(self):
        agent = self.make(responses=[measured()], config=Config(max_iterations=0))
        agent.run()
        def broken(*args):
            self.executor.read_failure = True
            raise RuntimeError('preview transport lost')
        self.executor.preview = broken
        agent.preview_checked({'name':'pan','value':5,'unit':'degree'})
        self.assertEqual(agent.state['stop_reason'], 'POSE_UNKNOWN')
        self.assertIsNone(agent.state['current']['image'])

    def test_preview_success_keeps_committed_snapshot(self):
        agent = self.make(responses=[measured()], config=Config(max_iterations=0))
        agent.run()
        before = deepcopy(agent.state['current'])
        candidate = agent.preview_checked({'name':'pan','value':5,'unit':'degree'})
        self.assertTrue(Path(candidate['path']).is_file())
        self.assertEqual(agent.state['current'], before)
        self.assertTrue(same_pose(self.executor.read_pose(), before['pose']))

    def test_corrupt_image_is_not_accepted(self):
        invalid = self.output/'corrupt.png'
        invalid.write_bytes(b'not a PNG file')
        state = self.make(responses=[measured()], outcomes=[{'frame':invalid}]).run()
        self.assertFalse(state['current']['valid'])
        self.assertIsNone(state['current']['score'])

    def test_subject_and_unsupported_goal_are_explicit(self):
        for subject, unsupported, reason in [('other', [], 'SUBJECT_MISMATCH'), ('red_cube', ['view_angle'], 'UNSUPPORTED_REQUIREMENT')]:
            response = measured()
            response['current']['subject'] = subject
            response['unsupported_requirements'] = unsupported
            state = self.make(responses=[response]).run()
            self.assertEqual(state['stop_reason'], reason)
            self.assertFalse(self.executor.trace)

    def test_raw_invalid_output_is_logged_as_valid_json(self):
        response = measured()
        response['current']['center'][0] = float('nan')
        self.make(responses=[response]).run()
        events = [json.loads(x) for x in (self.output/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        rejected = next(e for e in events if e['event']=='analysis_rejected')
        self.assertEqual(rejected['raw_output']['current']['center'][0], {'invalid_number':'nan'})

    def test_configuration_rejects_invalid_limits(self):
        for kwargs in ({'max_iterations':True}, {'patience':0}, {'composition_tolerance':float('nan')}):
            with self.subTest(kwargs=kwargs), self.assertRaises(AgentFault):
                Config(**kwargs)

    def test_scene_mapping_is_explicit(self):
        with self.assertRaises(AgentFault):
            load_scene('simple_near_001', {})
        with self.assertRaises(AgentFault):
            load_scene('api_connect_001', {'api_connect_001':ROOT/'lmh/scenes/simple/scene.json'})

    def test_logs_and_frozen_images_are_consistent(self):
        state = self.make().run()
        for sample in (state['current'], state['best']):
            self.assertTrue(Path(sample['image']['path']).is_file())
            self.assertEqual(self.tools.score(sample['image']['path'], str(B)), sample['score'])
            self.assertEqual(sample['capture_id'], sample['image']['capture_id'])
        events = [json.loads(x) for x in (self.output/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertIn('validation', [x['event'] for x in events])
        self.assertEqual(json.loads((self.output/'result.json').read_text(encoding='utf-8')), json.loads(json.dumps(state)))


    def test_three_iteration_budget_and_component_error_records(self):
        state = self.make(responses=[measured()]*4, outcomes=[{'frame':A}]*3,
                          config=Config(max_iterations=3,patience=5)).run()
        self.assertEqual(state['iterations'],3)
        self.assertEqual(state['stop_reason'],'MAX_ITERATIONS')
        events=[json.loads(line) for line in (self.output/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        evaluations=[e for e in events if e['event']=='composition_evaluated']
        self.assertEqual(len(evaluations),4)
        self.assertAlmostEqual(evaluations[-1]['snapshot']['composition_error']['horizontal'],.6)
        self.assertEqual(evaluations[-1]['snapshot']['composition_error']['vertical'],0)
        self.assertTrue(all(e['analysis_seconds']>=0 for e in evaluations))


class HybridAdapterTests(unittest.TestCase):
    def test_http_failure_is_audited_without_secret_or_retry(self):
        secret = 'test-only-placeholder-not-a-real-key'
        events = []
        body = {'error': {'code':'InvalidParameter', 'message':secret+' data:image/png;base64,AAAA'}, 'usage':{'total_tokens':0}}
        failure = HTTPError('https://example.invalid',400,'Bad Request',{},io.BytesIO(json.dumps(body).encode()))
        with patch.dict('os.environ', {'DASHSCOPE_API_KEY':secret}):
            client = CommercialModel(budget=2, permit_api=True, audit=lambda event,**fields:events.append({'event':event,**fields}))
            with patch('urllib.request.urlopen', side_effect=failure) as call:
                with self.assertRaises(AgentFault) as caught:
                    client.compare(A,B,'red_cube')
                self.assertEqual(caught.exception.reason, 'API_HTTP_ERROR')
                self.assertEqual(call.call_count, 1)
            self.assertEqual(client.used, 1)
        error = next(e for e in events if e['event']=='api_error')
        self.assertEqual(error['http_status'], 400)
        self.assertEqual(error['provider_error']['code'], 'InvalidParameter')
        self.assertGreaterEqual(error['seconds'], 0)
        self.assertNotIn(secret,json.dumps(events))
        self.assertNotIn('data:image',json.dumps(events))

    def test_non_json_http_error_body_is_not_logged(self):
        events = []
        with patch.dict('os.environ', {'DASHSCOPE_API_KEY':'test-only-placeholder-not-a-real-key'}):
            client = CommercialModel(budget=1, permit_api=True, audit=lambda event,**fields:events.append({'event':event,**fields}))
            failure = HTTPError('https://example.invalid',502,'Bad Gateway',{},io.BytesIO(b'private raw body'))
            with patch('urllib.request.urlopen', side_effect=failure):
                with self.assertRaises(AgentFault):client.compare(A,B,'red_cube')
        self.assertNotIn('private raw body',json.dumps(events))
        self.assertEqual(events[-1]['http_status'], 502)

    def test_permission_is_required_before_any_api_call(self):
        with self.assertRaises(AgentFault):
            CommercialModel(budget=1)

    def test_budget_and_truncation_without_network(self):
        with patch.dict('os.environ', {'DASHSCOPE_API_KEY':'test-only-placeholder-not-a-real-key'}):
            client = CommercialModel(budget=1, permit_api=True)
            response = io.BytesIO(json.dumps({'choices':[{'finish_reason':'length','message':{'content':'{"current":'}}]}).encode())
            with patch('urllib.request.urlopen', return_value=response) as call:
                with self.assertRaises(AgentFault) as error:
                    client.compare(A,B,'red_cube')
                self.assertEqual(error.exception.reason, 'MODEL_OUTPUT_TRUNCATED')
                with self.assertRaises(AgentFault) as error:
                    client.compare(A,B,'red_cube')
                self.assertEqual(error.exception.reason, 'API_BUDGET_EXHAUSTED')
                self.assertEqual(call.call_count, 1)

    def test_joint_model_parser_and_one_pair_request_without_network(self):
        with patch.dict('os.environ', {'DASHSCOPE_API_KEY':'test-only-placeholder-not-a-real-key'}):
            client = CommercialModel(budget=1, permit_api=True)
            response = io.BytesIO(json.dumps({'model':'mock-provider','choices':[{'finish_reason':'stop','message':{'content':json.dumps(measured())}}]}).encode())
            with patch('urllib.request.urlopen', return_value=response) as call:
                analysis = PairAnalyzer(client).analyze(A,B,'red_cube')
                request = call.call_args.args[0]
                body = json.loads(request.data)
                self.assertEqual(len([x for x in body['messages'][0]['content'] if x['type']=='image_url']), 2)
                self.assertEqual(analysis['current']['center'], [.2,.3])
                self.assertEqual(client.used, 1)

    def test_malformed_json_and_timeouts_are_not_retried(self):
        with patch.dict('os.environ', {'DASHSCOPE_API_KEY':'test-only-placeholder-not-a-real-key'}):
            for mode, reason in [('json','INVALID_MODEL_JSON'), ('timeout','API_CONNECTION_OR_TIMEOUT')]:
                client = CommercialModel(budget=2, permit_api=True)
                response = io.BytesIO(json.dumps({'choices':[{'finish_reason':'stop','message':{'content':'not JSON'}}]}).encode())
                kwargs = {'side_effect':TimeoutError('timeout')} if mode=='timeout' else {'return_value':response}
                with self.subTest(mode=mode), patch('urllib.request.urlopen', **kwargs) as call:
                    with self.assertRaises(AgentFault) as error:
                        client.compare(A,B,'red_cube')
                    self.assertEqual(error.exception.reason, reason)
                    self.assertEqual(call.call_count, 1)


if __name__ == '__main__':
    unittest.main()
