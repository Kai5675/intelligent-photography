"""Live Demo production path with fake HTTP/SSH endpoints; no paid/remote requests."""

from contextlib import ExitStack
from copy import deepcopy
import io
import importlib.util
import json
from pathlib import Path
import socket
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from hk_agent.adapters import ROOT
from hk_agent.core import AgentFault, same_pose
from hk_agent.demo_live import LivePolicy
from hk_agent.demo_service import DemoController, consume, empty_view, preset


def composition(x=.3, h=.2, tx=.5, th=.2):
    return {'current':{'subject':'red_cube','center':[x,.5],'height_ratio':h},
            'target':{'subject':'red_cube','center':[tx,.5],'height_ratio':th},
            'unsupported_requirements':[]}


class FakeLiveWorld:
    """External dependency fixture only; Agent, LMH, LiveExecutor and SFTP are real code."""
    def __init__(self, root, *, forbid_network=True):
        from hk_agent import sftp
        self.module = sftp
        self.root = Path(root)
        fake_home = self.root/'home'
        (fake_home/'.ssh').mkdir(parents=True, exist_ok=True)
        (fake_home/'.ssh/visionlab.password').write_text('offline-only-placeholder', encoding='utf-8')
        self.raw = json.loads((ROOT/'configs/rehearsal.json').read_text(encoding='utf-8'))
        self.baseline = json.loads((ROOT/self.raw['case_scenes'][self.raw['case_id']]).read_text(encoding='utf-8'))['start_pose']
        self.pose = deepcopy(self.baseline)
        self.calls, self.remote, self.api_payloads = [], {}, []
        self.renders = self.api_count = 0
        self.frames = [preset('horizontal')['initial']]+preset('horizontal')['frames']
        self.replies = [composition(), composition(.5)]
        self.fault = None
        self.hook = lambda stage: None
        self.stack = ExitStack()
        self.sock, self.transport, self.sftp = MagicMock(), MagicMock(), MagicMock()
        key = sftp.paramiko.RSAKey.generate(1024)
        self.transport.get_security_options.return_value.key_types = ('rsa-sha2-512',)
        self.transport.get_remote_server_key.return_value = key
        self.transport.is_authenticated.return_value = True
        self.sftp.stat.side_effect = lambda p: SimpleNamespace(st_size=len(self.remote[p]))
        self.sftp.get.side_effect = self.get
        config = {'hostname':'fake.invalid','port':12345,'user':'fake-user',
                  'host_key_alias':'fake-identity','known_hosts_files':[]}
        original_connect = socket.create_connection
        def connect(address, *args, **kwargs):
            if address[0] == 'fake.invalid':
                return self.sock
            if not forbid_network and address[0] in ('127.0.0.1','localhost'):
                return original_connect(address,*args,**kwargs)
            raise AssertionError('External sockets forbidden in offline fixture')
        patches = [patch.dict('os.environ',{'DASHSCOPE_API_KEY':'offline-only-key'}),
            patch.object(Path,'home',return_value=fake_home),
            patch('urllib.request.urlopen',side_effect=self.urlopen),
            patch.object(sftp.socket,'create_connection',side_effect=connect),
            patch.object(sftp.paramiko,'Transport',return_value=self.transport),
            patch.object(sftp.paramiko.SFTPClient,'from_transport',return_value=self.sftp),
            patch.object(sftp,'effective_config',return_value=config),
            patch.object(sftp,'trusted_keys',return_value={'ssh-rsa':key}),
            patch.object(sftp,'read_password',return_value='offline-only-placeholder'),
            patch('subprocess.run',side_effect=AssertionError('No SSH/SCP/native process'))]
        if forbid_network:
            patches.append(patch.object(socket,'socket',side_effect=AssertionError('No network')))
        for p in patches:
            self.stack.enter_context(p)
        self.controller = DemoController(self.root/'runs',
            live_policy=LivePolicy(True,True,True,5,4,4),
            camera_lock=self.root/'camera.lock', evidence_scope='offline_fixture')

    def close(self):
        if self.controller.active is not None:
            self.controller.active.cancel.set()
            self.controller.active.done.wait(10)
        self.stack.close()

    def get(self, remote, local, callback, prefetch):
        self.hook('download')
        if self.fault == 'download' and self.renders > 1:
            raise PermissionError('offline simulated file access failure')
        data = self.remote[remote]
        Path(local).write_bytes(data)
        callback(len(data),len(data))
        if self.fault == 'drift' and self.renders > 1:
            self.pose['location'][0] += .1

    def urlopen(self, request, **kwargs):
        payload = json.loads(request.data)
        if request.full_url == 'http://127.0.0.1:9877/mcp':
            p = payload['params']
            name, args = p['name'], p['arguments']
            self.calls.append((name,deepcopy(args)))
            self.hook(name)
            if name == 'get_scene_info':
                result = {'active_camera':'wrong' if self.fault=='scene' else self.raw['live']['expected_camera'],
                    'resolution':[512,512], 'render_engine':'BLENDER_EEVEE',
                    'objects':[{'name':n,'type':'MESH',**v} for n,v in self.raw['live']['expected_meshes'].items()]}
            elif name == 'get_camera_pose':
                result = deepcopy(self.pose)
            elif name == 'set_camera_pose':
                self.pose = {'location':[args[k] for k in ('x','y','z')],
                             'rotation':[args[k] for k in ('rx','ry','rz')]}
                result = {'ok':True}
            elif name == 'render_image':
                self.renders += 1
                if self.fault == 'render' and self.renders > 1:
                    return io.BytesIO(json.dumps({'error':{'message':'offline render failure'}}).encode())
                remote = args['output_dir']+'/'+args['filename']
                self.remote[remote] = Path(self.frames[min(self.renders-1,len(self.frames)-1)]).read_bytes()
                result = {'path':remote}
            else:
                raise AssertionError(name)
            return io.BytesIO(json.dumps({'result':{'content':[{'text':json.dumps(result)}]}}).encode())
        if not request.full_url.startswith('https://'):
            raise AssertionError('Unexpected endpoint')
        self.api_payloads.append(payload)
        self.api_count += 1
        self.hook('api')
        value = self.replies[min(self.api_count-1,len(self.replies)-1)]
        text = 'truncated {' if self.fault == 'json' else json.dumps(value)
        result = {'model':'offline-fake-model', 'usage':{'prompt_tokens':20,'completion_tokens':10,'total_tokens':30},
            'choices':[{'finish_reason':'stop','message':{'content':text}}]}
        reply = io.BytesIO(json.dumps(result).encode())
        reply.status = 200
        return reply


@unittest.skipUnless(importlib.util.find_spec('paramiko'), 'Optional SFTP dependency in .venv-demo')
class DemoLiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.world = FakeLiveWorld(Path(self.temp.name))
        self.addCleanup(self.world.close)
        self.controller = self.world.controller

    def run_task(self, **kwargs):
        job = self.controller.start('owner', delay=0, mode='live', **kwargs)
        self.assertTrue(job.done.wait(20))
        job.thread.join(1)
        self.job = job
        self.state = json.loads((job.output/'result.json').read_text(encoding='utf-8'))
        return self.state

    def assert_released(self):
        self.assertIsNone(self.controller.active)
        self.world.sftp.close.assert_called_once()
        self.world.transport.close.assert_called_once()
        self.world.sock.close.assert_called_once()

    def test_live_constructs_real_sftp_reuses_session_and_v33_control(self):
        state = self.run_task(max_iterations=2)
        self.assertEqual(state['stop_reason'],'BASIC_COMPOSITION_SATISFIED')
        self.assertEqual(state['actions'][0]['action']['value'],5)
        self.assertEqual(state['config']['center_tol'],.02)
        self.assertEqual(state['config']['step_policy'],{'mode':'adaptive'})
        self.assertEqual(state['api_requests_used'],2)
        self.assertEqual(self.world.transport.auth_password.call_count,1)
        self.assertEqual(self.world.sftp.get.call_count,2)
        self.assertEqual(state['new_renders'],2)
        self.assertFalse(same_pose(self.world.pose,self.world.baseline))
        self.assertEqual(state['camera_policy']['on_finish'],'keep_final_pose')
        view = consume(empty_view(mode='live'),self.job)
        self.assertEqual(len(view['history']),2)
        self.assertIn('VLM当前构图',view['analysis'])
        self.assertIn('大小相对误差',view['metrics'])
        self.assertIn('离线依赖模拟',view['summary'])
        self.assertEqual(view['final'],view['current'])
        self.assertEqual(view['final'],view['best'])
        self.assert_released()

    def test_zero_action_stop(self):
        self.world.replies = [composition(.5)]
        state = self.run_task(key='same',max_iterations=0,api_budget=1)
        self.assertEqual(state['iterations'],0)
        self.assertEqual(state['stop_reason'],'BASIC_COMPOSITION_SATISFIED')
        self.assertEqual(self.world.renders,1)
        self.assert_released()

    def test_multiple_rounds_stream_fresh_images_and_keep_original_prompt(self):
        self.world.replies = [composition(),composition(.4),composition(.5)]
        state = self.run_task(max_iterations=2)
        self.assertEqual(state['iterations'],2)
        self.assertEqual(self.world.api_count,3)
        self.assertEqual(self.world.sftp.get.call_count,3)
        self.assertEqual(state['transfer_statistics']['sftp_sessions'],1)
        self.assertEqual(state['transfer_statistics']['downloads_completed'],3)
        images = [p['messages'][0]['content'][1]['image_url']['url'] for p in self.world.api_payloads]
        self.assertEqual(len(set(images)),3)
        prompts = [p['messages'][0]['content'][0]['text'] for p in self.world.api_payloads]
        self.assertEqual(len(set(prompts)),1)
        view = consume(empty_view(mode='live'),self.job)
        self.assertEqual(len(view['rows']),3)
        self.assertEqual(len(view['history']),3)
        self.assertEqual(view['final'],state['current']['image']['path'])

    def test_final_result_can_differ_from_pixel_best(self):
        self.world.frames = [preset('horizontal')['target'],preset('horizontal')['initial']]
        state = self.run_task(max_iterations=1)
        view = consume(empty_view(mode='live'),self.job)
        self.assertNotEqual(view['final'],view['best'])
        self.assertEqual(state['best']['score'],1)

    def test_missing_key_fails_locally_without_camera_or_connection(self):
        with patch.dict('os.environ',{'DASHSCOPE_API_KEY':''}):
            state = self.run_task(max_iterations=1)
        self.assertEqual(state['stop_reason'],'MISSING_API_KEY')
        self.assertEqual(self.world.calls,[])
        self.world.transport.auth_password.assert_not_called()

    def test_missing_password_stops_preflight_before_reset(self):
        (Path.home()/'.ssh/visionlab.password').unlink()
        state = self.run_task(max_iterations=1)
        self.assertEqual(state['stop_reason'],'PASSWORD_FILE_MISSING')
        self.assertEqual(self.world.renders,0)
        self.assertFalse(any(n=='set_camera_pose' for n,a in self.world.calls))

    def test_unmeasurable_upload_rejected_before_external_calls(self):
        from PIL import Image
        blank = Path(self.temp.name)/'blank.png'
        Image.new('RGB',(512,512),'white').save(blank)
        state = self.run_task(target=str(blank),target_confirmed=True,max_iterations=1)
        self.assertEqual(state['stop_reason'],'SUBJECT_NOT_MEASURED')
        self.assertEqual(self.world.calls,[])

    def test_invalid_model_numbers_do_not_reach_lmh_motion(self):
        bad = composition(); bad['current']['center'] = [True,.5]
        self.world.replies = [bad]
        state = self.run_task(max_iterations=1)
        self.assertEqual(state['iterations'],0)
        self.assertNotEqual(state['stop_reason'],'BASIC_COMPOSITION_SATISFIED')
        self.assert_released()

    def test_model_timeout_has_no_retry_and_releases_resources(self):
        def hook(stage):
            if stage=='api': raise TimeoutError('offline fake timeout')
        self.world.hook = hook
        state = self.run_task(max_iterations=1)
        self.assertEqual(self.world.api_count,1)
        self.assertEqual(state['api_requests_used'],1)
        self.assertEqual(state['iterations'],0)
        self.assert_released()

    def test_camera_changes_while_vlm_reports_stop_invalidates_final_image(self):
        self.world.replies = [composition(.5)]
        def hook(stage):
            if stage=='api': self.world.pose['location'][0] += .1
        self.world.hook = hook
        state = self.run_task(max_iterations=0)
        self.assertEqual(state['stop_reason'],'FINAL_POSE_MISMATCH')
        self.assertFalse(state['current']['valid'])
        self.assertIsNone(consume(empty_view(mode='live'),self.job)['final'])
        self.assert_released()

    def test_incremental_view_updates_before_task_finishes(self):
        entered,release = Event(),Event()
        def hook(stage):
            if stage=='api': entered.set(); release.wait(10)
        self.world.hook = hook
        job = self.controller.start('owner',mode='live',max_iterations=1)
        self.assertTrue(entered.wait(10))
        try:
            view = consume(empty_view(mode='live'),job)
            self.assertTrue(view['busy'])
            self.assertEqual(len(view['history']),1)
            self.assertIn('VLM正在分析',' '.join(view['notes']))
            self.assertIsNotNone(view['current'])
            self.assertIsNone(view['final'])
        finally:
            self.controller.stop('owner'); release.set()
        self.assertTrue(job.done.wait(10))

    def test_fine_adaptive_action_not_old_fixed_step(self):
        self.world.replies = [composition(.47),composition(.5)]
        state = self.run_task(max_iterations=1)
        self.assertAlmostEqual(state['actions'][0]['action']['value'],1.35)

    def test_api_budget_stops_before_action_without_feedback_capacity(self):
        state = self.run_task(api_budget=1,max_iterations=2)
        self.assertEqual(state['stop_reason'],'API_BUDGET_EXHAUSTED')
        self.assertEqual(state['iterations'],0)
        self.assertEqual(self.world.renders,1)

    def test_action_limit_after_last_analysis(self):
        self.world.replies = [composition(),composition(.4)]
        state = self.run_task(max_iterations=1)
        self.assertEqual(state['stop_reason'],'MAX_ITERATIONS')
        self.assertEqual(self.world.api_count,2)

    def test_bad_vlm_output_closes_everything(self):
        self.world.fault = 'json'
        state = self.run_task(max_iterations=1)
        self.assertNotEqual(state['stop_reason'],'BASIC_COMPOSITION_SATISFIED')
        self.assertEqual(state['iterations'],0)
        self.assert_released()

    def test_validate_rejected_no_camera_motion(self):
        with patch('hk_agent.adapters.LMHTools.validate',return_value={'ok':False,'reason':'offline rejection'}):
            state = self.run_task(max_iterations=1)
        self.assertEqual(state['stop_reason'],'ACTION_REJECTED')
        self.assertEqual(self.world.renders,1)
        self.assertTrue(same_pose(self.world.pose,self.world.baseline))

    def test_render_download_and_pose_failure_invalidate_current_without_replay(self):
        for failure in ('render','download','drift'):
            with self.subTest(failure=failure):
                self.world.fault = failure
                self.world.renders = self.world.api_count = 0
                self.world.pose = deepcopy(self.world.baseline)
                state = self.run_task(max_iterations=1)
                self.assertEqual(state['stop_reason'],'EXECUTION_OR_IMAGE_FAILED')
                self.assertFalse(state['current']['valid'])
                self.assertIsNone(state['current']['image'])
                self.assertIsNone(state['current']['score'])
                self.assertEqual(state['iterations'],1)
                self.assertEqual(self.world.renders,2)
                self.assertIsNotNone(state['best'])

    def test_scene_mismatch_blocks_reset_and_api(self):
        self.world.fault = 'scene'
        state = self.run_task(max_iterations=1)
        self.assertEqual(state['stop_reason'],'WRONG_REMOTE_SCENE')
        self.assertEqual(self.world.api_count,0)
        self.assertFalse(any(n=='set_camera_pose' for n,a in self.world.calls))

    def test_stop_during_api_waits_then_blocks_action_and_keeps_capture(self):
        entered, release = Event(),Event()
        def hook(stage):
            if stage=='api':
                entered.set(); release.wait(10)
        self.world.hook = hook
        job = self.controller.start('owner',mode='live',max_iterations=1)
        self.assertTrue(entered.wait(10))
        try:
            with self.assertRaises(AgentFault): self.controller.start('other')
            with self.assertRaises(AgentFault): self.controller.reset('owner')
            self.controller.stop('owner')
        finally:
            release.set()
        self.assertTrue(job.done.wait(10))
        state = json.loads((job.output/'result.json').read_text(encoding='utf-8'))
        self.assertEqual(state['stop_reason'],'USER_STOPPED')
        self.assertEqual(state['iterations'],0)
        self.assertTrue(state['current']['valid'])
        self.assertEqual(self.world.renders,1)
        self.controller.reset('owner')
        self.assertTrue(same_pose(self.world.pose,self.world.baseline))

    def test_stop_after_dispatched_motion_finishes_capture_no_further_action(self):
        def hook(stage):
            if stage=='render_image' and self.world.renders==1:
                self.controller.stop('owner')
        self.world.hook = hook
        state = self.run_task(max_iterations=2)
        self.assertEqual(state['stop_reason'],'USER_STOPPED')
        self.assertEqual(state['iterations'],1)
        self.assertTrue(state['current']['valid'])
        self.assertEqual(self.world.api_count,1)
        self.assertEqual(self.world.renders,2)

    def test_stop_at_camera_dispatch_reads_back_without_new_write(self):
        def stop_validation(agent, action):
            result = original_validate(agent,action)
            self.controller.stop('owner')
            return result
        from hk_agent.demo_service import DemoAgent
        original_validate = DemoAgent.validate_action
        with patch.object(DemoAgent,'validate_action',stop_validation):
            state = self.run_task(max_iterations=1)
        self.assertEqual(state['stop_reason'],'USER_STOPPED')
        self.assertEqual(self.world.renders,1)

    def test_stop_after_reservation_is_checked_at_actual_camera_dispatch(self):
        from hk_agent.demo_live import TaskBudget
        original = TaskBudget.reserve_action
        def reserve_then_stop(budget):
            original(budget)
            budget.job.cancel.set()
        with patch.object(TaskBudget,'reserve_action',reserve_then_stop):
            state = self.run_task(max_iterations=1)
        self.assertEqual(state['stop_reason'],'USER_STOPPED')
        self.assertEqual(state['iterations'],1)  # Intent was recorded; camera write was not sent.
        self.assertEqual(self.world.renders,1)
        self.assertEqual(sum(n=='set_camera_pose' for n,a in self.world.calls),1)  # Reset only.
        self.assertFalse(state['current']['valid'])
        self.assertTrue(same_pose(state['current']['pose'],self.world.baseline))
        self.assert_released()

    def test_final_pose_unknown_stops_without_blind_restore(self):
        self.world.replies = [composition(.5)]
        def hook(stage):
            if stage=='get_camera_pose' and self.world.api_count:
                raise TimeoutError('offline unknown pose')
        self.world.hook = hook
        state = self.run_task(max_iterations=0)
        self.assertEqual(state['stop_reason'],'POSE_UNKNOWN')
        self.assertIsNone(state['current']['pose'])
        self.assertFalse(state['current']['valid'])
        self.assertEqual(sum(n=='set_camera_pose' for n,a in self.world.calls),1)
        self.assert_released()

    def test_default_controller_cannot_enable_live_from_web_inputs(self):
        controller = DemoController(Path(self.temp.name)/'denied')
        with self.assertRaises(AgentFault): controller.start('x',mode='live')
        self.assertIsNone(controller.active)
        self.assertEqual(self.world.api_count,0)

    def test_upload_confirmation_and_subject_admission(self):
        with self.assertRaises(AgentFault):
            self.controller.start('x',mode='live',target=preset('same')['target'])
        with self.assertRaises(AgentFault):
            self.controller.start('x',mode='live',subject='blue_sphere')

    def test_local_camera_lease_prevents_second_demo_process_owner(self):
        from hk_agent.demo_live import CameraLease
        lease = CameraLease(self.controller.camera_lock)
        try:
            with self.assertRaises(AgentFault): self.controller.start('x',mode='live')
        finally:
            lease.close()
        state = self.run_task(max_iterations=0)
        self.assertEqual(state['stop_reason'],'MAX_ITERATIONS')

    def test_bad_startup_or_browser_budget_rejected(self):
        for kwargs in ({'api_budget':6},{'max_iterations':5},{'api_budget':True},{'key':'same','max_iterations':1}):
            with self.subTest(kwargs=kwargs),self.assertRaises(AgentFault):
                self.controller.start('x',mode='live',**kwargs)
        for policy in (LivePolicy(True,False,True,2,1,1),LivePolicy(True,True,True,6,1,1)):
            with self.assertRaises(AgentFault): policy.validate()


if __name__ == '__main__':
    unittest.main()
