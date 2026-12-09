"""Live adapter contract tests, with networking and native processes forbidden."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from hk_agent.adapters import ROOT, LMHTools, ImageStore, FixtureModel, PairAnalyzer
from hk_agent.core import Agent, AgentFault, Config, same_pose
from hk_agent.live import LiveExecutor, SCPImages, OpenCVRedFixtureMeasurement


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        shutil.copytree(ROOT/'configs/hk-fixture',self.root/'context')
        self.config=json.loads((ROOT/'configs/rehearsal.json').read_text(encoding='utf-8'))
        self.scene=json.loads((self.root/'context/scenes/hk_color_geometry/scene.json').read_text(encoding='utf-8'))
        self.pose=deepcopy(self.scene['start_pose']);self.calls=[];self.fault=None;self.render_count=0
        self.tools=LMHTools()
        self.target=self.root/'target.png';self.image(self.target)
        for guard in (patch.object(socket,'socket',side_effect=AssertionError('No network')),
                      patch('subprocess.run',side_effect=AssertionError('No native processes'))):
            guard.start();self.addCleanup(guard.stop)

    @staticmethod
    def image(path, two=False, yellow=False):
        im=Image.new('RGB',(512,512),(80,80,80));draw=ImageDraw.Draw(im)
        draw.rectangle((180,200,279,299),fill=(230,25,20))
        if two:draw.rectangle((340,200,439,299),fill=(230,25,20))
        if yellow:draw.rectangle((330,150,400,300),fill=(240,200,20))
        im.save(path,format='PNG')

    def call(self,name,args=None):
        args=args or {};self.calls.append((name,deepcopy(args)))
        if name=='get_scene_info':
            return {'active_camera':'Wrong' if self.fault=='identity' else 'HK_Stage3_Camera','resolution':[512,512],'render_engine':'BLENDER_EEVEE',
                    'objects':[{'name':n,'type':'MESH',**v} for n,v in self.config['live']['expected_meshes'].items()]}
        if name=='get_camera_pose':
            if self.fault=='unknown' and self.render_count:raise RuntimeError('Unknown actual pose')
            return deepcopy(self.pose)
        if name=='set_camera_pose':
            self.pose={'location':[args[k] for k in ('x','y','z')],'rotation':[args[k] for k in ('rx','ry','rz')]};return {'ok':True}
        if name=='render_image':
            self.render_count+=1
            if self.fault=='render':raise self.tools.ns['ToolError']('Renderer failed after pose change')
            if self.fault=='path':return {'path':'D:/private/unrelated.png'}
            return {'path':args['output_dir']+'/'+args['filename']}
        raise AssertionError(name)

    def transfer(self,remote):
        owner=self
        class Transfer:
            def download(self,path,capture_id):
                if owner.fault=='download':raise AgentFault('TRANSFER_FAILED','Explicit simulated SCP failure')
                file=owner.root/(capture_id+'.png');owner.image(file)
                if owner.render_count>1:
                    with Image.open(file) as im:
                        im.putpixel((0,0),(1,2,3));im.save(file)
                if owner.fault=='drift':owner.pose['location'][0]+=.1
                return {'path':str(file),'size':[512,512]}
        return Transfer()

    def make(self):
        self.executor=LiveExecutor(self.tools,context=self.root/'context',case_id='hk_color_geometry',
            expected_camera='HK_Stage3_Camera',expected_meshes=self.config['live']['expected_meshes'],
            transfer_factory=self.transfer,call=self.call)
        self.agent=Agent(tools=self.tools,analyzer=PairAnalyzer(FixtureModel()),executor=self.executor,
            images=ImageStore(self.root/'frames'),scene=self.scene,case_id='hk_color_geometry',subject='red_cube',
            target=self.target,output=self.root/'run',config=Config(max_iterations=1))
        return self.agent

    def test_real_adapter_contract_uses_fresh_capture_ids_and_current_pose(self):
        agent=self.make();self.assertTrue(agent.initialize())
        first=deepcopy(agent.state['current'])
        self.assertTrue(agent.execute_action({'name':'truck','value':.25,'unit':'scene_unit'}))
        last=agent.state['current']
        self.assertNotEqual(first['capture_id'],last['capture_id'])
        self.assertNotEqual(first['image']['sha256'],last['image']['sha256'])
        self.assertIn('LIVE_BLENDER_RENDER',last['image']['source'])
        self.assertTrue(same_pose(last['pose'],self.pose));self.assertTrue(last['valid'])
        self.assertEqual(last,agent.state['actions'][0]['after'])
        renders=[a for n,a in self.calls if n=='render_image']
        self.assertEqual(len({a['filename'] for a in renders}),2)
        self.assertTrue(all(self.agent.state['run_id'] in a['filename'] for a in renders))

    def test_step_render_failure_does_not_retry_or_assume_unchanged_pose(self):
        agent=self.make();agent.initialize();before=deepcopy(self.pose);self.fault='render'
        self.assertFalse(agent.execute_action({'name':'truck','value':.25,'unit':'scene_unit'}))
        self.assertFalse(same_pose(before,self.pose));self.assertEqual(self.render_count,2)
        self.assertEqual(agent.state['current']['pose'],self.pose)
        self.assertIsNone(agent.state['current']['image']);self.assertIsNone(agent.state['current']['score'])

    def test_download_failure_invalidates_image_after_motion(self):
        agent=self.make();agent.initialize();self.fault='download'
        audit=[]
        self.executor.audit=lambda event,**fields:audit.append((event,fields))
        self.assertFalse(agent.execute_action({'name':'pan','value':5,'unit':'degree'}))
        self.assertFalse(agent.state['current']['valid']);self.assertIsNone(agent.state['current']['score'])
        self.assertEqual(agent.state['current']['pose'],self.pose)
        failed=[fields for event,fields in audit if event=='transfer_failed']
        self.assertEqual(len(failed),1)
        self.assertGreaterEqual(failed[0]['seconds_including_manual_auth'],0)

    def test_transfer_configuration_change_stops_before_camera_write(self):
        from unittest.mock import Mock
        agent=self.make();self.assertTrue(agent.initialize());before=deepcopy(self.pose)
        writes=len([n for n,a in self.calls if n=='set_camera_pose'])
        self.executor.transfer.check_configuration=Mock(side_effect=AgentFault('SSH_CONFIG_CHANGED','SSH_CONFIG_CHANGED'))
        self.assertFalse(agent.execute_action({'name':'pan','value':5,'unit':'degree'}))
        self.assertEqual(writes,len([n for n,a in self.calls if n=='set_camera_pose']))
        self.assertEqual(self.pose,before)
        self.assertFalse(agent.state['current']['valid'])
        self.assertEqual(self.render_count,1)

    def test_executor_closes_owned_transfer_on_explicit_cleanup(self):
        from unittest.mock import Mock
        agent=self.make();self.assertTrue(agent.initialize())
        self.executor.transfer.close=Mock()
        self.executor.close()
        self.executor.transfer.close.assert_called_once()

    def test_unknown_pose_stops_and_never_blindly_restores(self):
        agent=self.make();agent.initialize();self.fault='unknown'
        self.assertFalse(agent.execute_action({'name':'pan','value':5,'unit':'degree'}))
        self.assertEqual(agent.state['stop_reason'],'POSE_UNKNOWN')
        writes=len([n for n,a in self.calls if n=='set_camera_pose'])
        with self.assertRaises(RuntimeError):self.executor.restore_baseline()
        self.assertEqual(writes,len([n for n,a in self.calls if n=='set_camera_pose']))

    def test_wrong_scene_rejected_before_reset(self):
        agent=self.make();self.fault='identity';self.assertFalse(agent.initialize())
        self.assertFalse(any(n=='set_camera_pose' for n,a in self.calls))

    def test_invalid_render_path_and_download_pose_drift_rejected(self):
        for fault in ('path','drift'):
            with self.subTest(fault=fault):
                agent=self.make();self.fault=fault
                self.assertFalse(agent.initialize());self.assertFalse(agent.state['current']['valid'])

    def test_preview_restores_pose_and_keeps_committed_observation(self):
        agent=self.make();agent.initialize();before=deepcopy(agent.state['current'])
        self.assertIsNotNone(agent.preview_checked({'name':'pan','value':5,'unit':'degree'}))
        self.assertEqual(agent.state['current'],before)
        self.assertTrue(same_pose(self.pose,before['pose']))

    def test_preview_render_failure_confirms_restoration(self):
        agent=self.make();agent.initialize();before=deepcopy(self.pose);self.fault='render'
        self.assertIsNone(agent.preview_checked({'name':'pan','value':5,'unit':'degree'}))
        self.assertTrue(same_pose(before,self.pose));self.assertEqual(agent.state['stop_reason'],'PREVIEW_FAILED_RESTORED')

    def test_config_mutation_rejected_before_write(self):
        agent=self.make();file=self.root/'context/data/manifest.csv';file.write_text(file.read_text()+'\n')
        self.assertFalse(agent.initialize());self.assertFalse(any(n=='set_camera_pose' for n,a in self.calls))

    def test_unavailable_manifest_rejects_executor_before_transport(self):
        file=self.root/'context/data/manifest.csv';file.write_text(file.read_text().replace(',available',','))
        with self.assertRaises(self.tools.ns['ToolError']):self.make()
        self.assertFalse(self.calls)

    def test_external_camera_move_is_not_silently_used_as_action_start(self):
        agent=self.make();agent.initialize();self.pose['location'][0]+=.1
        count=len([n for n,a in self.calls if n=='set_camera_pose'])
        with self.assertRaises(AgentFault):self.executor.step({'name':'truck','value':.25,'unit':'scene_unit'},'hk_color_geometry')
        self.assertEqual(count,len([n for n,a in self.calls if n=='set_camera_pose']))

    def test_scp_validation_atomicity_and_no_retry(self):
        remote='D:/Virtual_flat/hk/tests/hk-unit'
        downloader=SCPImages(self.root/'download',remote)
        def native(command,**kwargs):
            self.assertIn('StrictHostKeyChecking=yes',command)
            self.assertIn('NumberOfPasswordPrompts=3',command)
            for stream in ('stdin','stdout','stderr','input'):
                self.assertIsNone(kwargs.get(stream))
            self.image(Path(command[-1]));return subprocess.CompletedProcess(command,0)
        with patch('subprocess.run',side_effect=native) as process:
            result=downloader.download(remote+'/capture.png','capture')
        self.assertEqual(process.call_count,1);self.assertTrue(Path(result['path']).exists())
        self.assertFalse(list((self.root/'download').glob('*.part')))
        with self.assertRaises(AgentFault):downloader.download('D:/private/image.png','other')
        with patch('subprocess.run',return_value=subprocess.CompletedProcess([],255)) as process:
            with self.assertRaisesRegex(AgentFault,'SCP exit 255; no retry'):
                downloader.download(remote+'/failed.png','failed')
        self.assertEqual(process.call_count,1)

    def test_scp_wrong_size_and_timeout_cleanup(self):
        remote='D:/Virtual_flat/hk/tests/hk-unit';downloader=SCPImages(self.root/'download',remote)
        def small(command,**kwargs):
            Image.new('RGB',(16,16)).save(command[-1],format='PNG');return subprocess.CompletedProcess(command,0)
        with patch('subprocess.run',side_effect=small):
            with self.assertRaises(AgentFault):downloader.download(remote+'/small.png','small')
        with patch('subprocess.run',side_effect=subprocess.TimeoutExpired('scp',180)):
            with self.assertRaises(AgentFault):downloader.download(remote+'/timeout.png','timeout')
        self.assertFalse(list((self.root/'download').iterdir()))

    def test_opencv_measures_pixels_and_rejects_ambiguity(self):
        measure=OpenCVRedFixtureMeasurement();self.image(self.target,yellow=True)
        result=measure.measure(self.target,'red_cube')
        self.assertEqual(result['center'],[229.5/512,249.5/512]);self.assertEqual(result['height_ratio'],100/512)
        self.image(self.target,two=True)
        with self.assertRaises(AgentFault):measure.measure(self.target,'red_cube')
        Image.new('RGB',(512,512)).save(self.target)
        with self.assertRaises(AgentFault):measure.measure(self.target,'red_cube')

    def test_opencv_remeasures_each_image_without_cached_composition(self):
        measure=OpenCVRedFixtureMeasurement();before=measure.measure(self.target,'red_cube')
        im=Image.new('RGB',(512,512));ImageDraw.Draw(im).rectangle((200,200,299,299),fill=(230,25,20));im.save(self.target)
        after=measure.measure(self.target,'red_cube')
        self.assertAlmostEqual(after['center'][0]-before['center'][0],20/512)

    def test_cli_rejects_remote_without_opt_in_and_paid_live_requests(self):
        from hk_agent.__main__ import main
        with self.assertRaises(SystemExit):main(['--mode','rehearsal'])
        with self.assertRaises(SystemExit):main(['--mode','live','--allow-remote'])
        with self.assertRaises(SystemExit):main(['--mode','rehearsal','--allow-remote','--max-iterations','2'])

    def test_capture_from_another_run_or_changed_download_is_not_accepted(self):
        agent=self.make();agent.initialize()
        capture={'pose':self.pose,'frame':str(self.target),'capture_id':'foreign','source':'TEST_ONLY','run_id':'other'}
        with self.assertRaises(AgentFault):agent.accept(capture)
        capture.pop('run_id');capture['transfer']={'sha256':'not-the-actual-hash'}
        with self.assertRaises(AgentFault):agent.accept(capture)

    def test_multiround_requires_explicit_rehearsal_budget_and_never_exceeds_three(self):
        from hk_agent.__main__ import main
        for options in (['--max-iterations','4','--allow-multiround'],
                        ['--max-iterations','3'],):
            with self.assertRaises(SystemExit):
                main(['--mode','rehearsal','--allow-remote',*options])
        with patch('hk_agent.live.LiveExecutor',side_effect=RuntimeError('approved factory')):
            with self.assertRaisesRegex(RuntimeError,'approved factory'):
                main(['--mode','rehearsal','--allow-remote','--allow-multiround','--max-iterations','3'])

    def test_cd_budget_reservations_and_explicit_six_action_cap(self):
        import runpy
        from hk_agent.__main__ import main
        module=runpy.run_path(str(ROOT/'scripts/verify-live-loop.py'))
        Budget=module['ExperimentBudget'];record={};saved=[]
        c=Budget(record,lambda:saved.append(True),'C');d=Budget(record,lambda:None,'D');target=Budget(record,lambda:None,'D-target')
        for _ in range(3):c.reserve_action()
        for _ in range(6):d.reserve_action()
        for _ in range(2):target.reserve_action()
        before=deepcopy(record)
        with self.assertRaises(RuntimeError):d.reserve_action()
        self.assertEqual(record,before)
        for _ in range(4):c.reserve_render()
        for _ in range(7):d.reserve_render()
        for _ in range(2):target.reserve_render()
        self.assertEqual(sum(record['budget']['renders'].values()),13)
        with self.assertRaises(RuntimeError):target.reserve_render()
        with patch('hk_agent.live.LiveExecutor',side_effect=RuntimeError('approved-six')):
            with self.assertRaisesRegex(RuntimeError,'approved-six'):
                main(['--mode','rehearsal','--allow-remote','--allow-multiround','--rehearsal-action-cap','6','--max-iterations','6'])
        with self.assertRaises(SystemExit):main(['--rehearsal-action-cap','13'])

    def test_ef_budget_and_explicit_twelve_action_cap(self):
        import runpy
        from hk_agent.__main__ import main
        module=runpy.run_path(str(ROOT/'scripts/verify-live-loop.py'))
        budget=module['EFExperimentBudget']
        record={'budget':{'actions':{'E':12,'F':5,'E-target':4,'F-target':2},'renders':{}}}
        f=budget(record,lambda:None,'F');f.reserve_action()
        with self.assertRaises(RuntimeError):f.reserve_action()
        with self.assertRaises(RuntimeError):budget(record,lambda:None,'E-target').reserve_action()
        record['budget']['renders']={'E':13,'F':7,'E-target':2,'F-target':2}
        with self.assertRaises(RuntimeError):f.reserve_render()
        with patch('hk_agent.live.LiveExecutor',side_effect=RuntimeError('approved-twelve')):
            with self.assertRaisesRegex(RuntimeError,'approved-twelve'):
                main(['--mode','rehearsal','--allow-remote','--allow-multiround',
                      '--rehearsal-action-cap','12','--max-iterations','12'])

    def test_ef_continuation_requires_safe_completed_or_budget_stop(self):
        import runpy
        may_continue=runpy.run_path(str(ROOT/'scripts/verify-live-loop.py'))['ef_may_continue']
        state={'stop_reason':'MAX_ITERATIONS','errors':[],'restoration':{'ok':True}}
        self.assertTrue(may_continue(state,0))
        state['stop_reason']='EXECUTION_OR_IMAGE_FAILED'
        self.assertFalse(may_continue(state,1))
        state['stop_reason']='BASIC_COMPOSITION_SATISFIED';state['restoration']['ok']=False
        self.assertFalse(may_continue(state,0))
        state['restoration']['ok']=True;state['errors']=['unknown pose']
        self.assertFalse(may_continue(state,0))

    def test_ef_reuse_checks_target_without_replaying_old_state(self):
        import runpy
        module=runpy.run_path(str(ROOT/'scripts/verify-live-loop.py'))
        source=ROOT/'test-results/loop-ef-20261203'
        # The old experiment driver must reject the new active algorithm. Test its
        # historical success path against actual archived v3.2 bytes in a temp tree.
        with self.assertRaisesRegex(RuntimeError,'baseline differs'):
            module['reuse_e_target'](source,self.config)
        import zipfile
        frozen=self.root/'frozen';(frozen/'lmh').mkdir(parents=True)
        shutil.copytree(ROOT/'configs/hk-fixture',frozen/'configs/hk-fixture')
        with zipfile.ZipFile(ROOT/'lmh/docs/deliveries/v3.2-20261202/runtime.zip') as archive:
            (frozen/'lmh/agent_tools.py').write_bytes(archive.read('agent_tools.py'))
        with patch.dict(module['reuse_e_target'].__globals__,{'ROOT':frozen}):
            reused=module['reuse_e_target'](source,self.config)
        self.assertEqual(reused['new_target_images'],0)
        self.assertEqual(reused['new_preparation_actions'],0)
        self.assertNotIn('actions',reused)
        self.assertNotIn('candidates',reused)
        other=deepcopy(self.config);other['subject']='wrong_subject'
        with self.assertRaisesRegex(RuntimeError,'context differs'):
            module['reuse_e_target'](source,other)
        temporary=self.root/'prior';temporary.mkdir()
        original=json.loads((source/'experiment.json').read_text(encoding='utf-8'))
        original['E_target']['accepted']['capture']['transfer']['sha256']='0'*64
        (temporary/'experiment.json').write_text(json.dumps(original),encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError,'hash mismatch'):
            module['reuse_e_target'](temporary,self.config)

    def test_ef_reused_target_budget_is_twenty_two_new_renders(self):
        import runpy
        budget=runpy.run_path(str(ROOT/'scripts/verify-live-loop.py'))['EFExperimentBudget']
        record={'limits':{'renders_total':22},'budget':{'actions':{},'renders':{'E':13,'F':7,'F-target':2}}}
        with self.assertRaises(RuntimeError):budget(record,lambda:None,'E-target').reserve_render()

    def test_ef_target_screening_rejects_cropping_and_excessive_coupling(self):
        import runpy
        accept=runpy.run_path(str(ROOT/'scripts/verify-live-loop.py'))['ef_target_acceptable']
        baseline={'center':[.35,.5],'height_ratio':.20}
        comp={'center':[.36,.5],'height_ratio':.35,'bounds':[.25,.325,.47,.675]}
        self.assertTrue(accept('E',comp,baseline)[0])
        comp['center'][0]=.45
        self.assertFalse(accept('E',comp,baseline)[0])
        comp={'center':[.35,.7],'height_ratio':.21,'bounds':[.25,.595,.45,.805]}
        self.assertTrue(accept('F',comp,baseline)[0])
        comp['bounds'][3]=.99
        self.assertFalse(accept('F',comp,baseline)[0])

    def test_action_budget_rejection_occurs_before_camera_write(self):
        agent=self.make();agent.initialize()
        budget=unittest.mock.Mock();budget.reserve_action.side_effect=RuntimeError('No action budget')
        self.executor.budget=budget
        before=deepcopy(self.pose);writes=len([n for n,a in self.calls if n=='set_camera_pose'])
        self.assertFalse(agent.execute_action({'name':'pan','value':5,'unit':'degree'}))
        self.assertEqual(self.pose,before)
        self.assertEqual(writes,len([n for n,a in self.calls if n=='set_camera_pose']))
        budget.reserve_render.assert_not_called()

    def test_C_failure_prevents_D_preparation(self):
        import runpy
        module=runpy.run_path(str(ROOT/'scripts/verify-live-loop.py'))
        root=self.root/'cd'
        def failed(args,**kwargs):
            out=Path(args[args.index('--output')+1]);out.mkdir(parents=True)
            (out/'result.json').write_text(json.dumps({'run_id':'unit','iterations':2,'stop_reason':'EXECUTION_OR_IMAGE_FAILED','restoration':{'ok':True},'api_requests_used':0}),encoding='utf-8')
            return 1
        module['run_supplement'].__globals__['agent_main']=failed
        with self.assertRaises(RuntimeError):module['run_supplement'](root)
        self.assertFalse((root/'D-target').exists());self.assertFalse((root/'D').exists())


if __name__=='__main__':unittest.main()
