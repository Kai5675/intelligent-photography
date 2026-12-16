"""Consolidated delivery checks. Never run delivered scripts or real transports."""

import ast
import csv
import hashlib
import json
import runpy
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from hk_agent.adapters import ROOT, LMHTools, MockExecutor, load_scene

VENDOR = ROOT/'lmh'


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(socket, 'socket', side_effect=AssertionError('Network forbidden'))
        guard.start()
        self.addCleanup(guard.stop)
        self.tools = LMHTools()

    def test_selected_source_is_preserved_and_old_unpack_trees_are_gone(self):
        with (VENDOR/'docs/deliveries/v3.3r2-20261209/versions.csv').open(encoding='utf-8-sig',newline='') as file:
            entries=list(csv.DictReader(file))
        # The upstream inventory stays immutable. Pin both sides of the local fork.
        delta = read_json(VENDOR/'semantic-version.json')['changes']
        self.assertEqual(set(delta), {'agent_tools.py', 'interfaces/tools.json', 'interfaces/tools.zh.json'})
        self.assertEqual(self.tools.identity['sha256'], delta['agent_tools.py']['sha256'])
        for entry in entries:
            path = entry['target_path']
            pin = delta.get(path, {'base': entry['sha256'], 'sha256': entry['sha256']})
            self.assertEqual(pin['base'], entry['sha256'])
            self.assertEqual(hashlib.sha256((VENDOR/path).read_bytes()).hexdigest(), pin['sha256'])
        self.assertFalse((VENDOR/'json').exists())
        self.assertFalse((VENDOR/'scene.json').exists())
        self.assertFalse(list(VENDOR.rglob('backup_*')))

    def test_active_manifest_images_scenes_and_stop_pair_resolve(self):
        from PIL import Image
        path = VENDOR/'data/manifest.csv'
        with path.open(encoding='utf-8', newline='') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len({r['case_id'] for r in rows}), len(rows))
        active = [r for r in rows if r['availability'] == 'available']
        self.assertEqual(len(active), 5)
        for row in active:
            with self.subTest(case=row['case_id']):
                config = (path.parent/row['scene_config']).resolve()
                scene = load_scene(row['case_id'], {row['case_id']:config})
                self.assertEqual(scene['scene'], row['scene'])
                for name in ('current', 'target'):
                    with Image.open(path.parent/row[name]) as image:
                        image.load()
                        self.assertEqual(list(image.size), [int(x) for x in row['image_size'].split('x')])
                if row['case_id'] == 'stop_001':
                    self.assertEqual(row['current'], row['target'])
        missing = [r for r in rows if r['availability'] != 'available']
        self.assertEqual([r['case_id'] for r in missing], ['api_connect_001'])

    def test_updated_schema_and_scene_mapping_match_runtime(self):
        en = read_json(VENDOR/'interfaces/tools.json')
        zh = read_json(VENDOR/'interfaces/tools.zh.json')
        self.assertIn('_image_coord', en)
        self.assertIn('_图像坐标约定', zh)
        self.assertIn('explain', en['goal_to_actions']['params'])
        self.assertIn('current_pose', en['validate']['params'])
        for case, scene in [('simple_near_001','simple'), ('complex_far_001','complex')]:
            self.assertEqual(self.tools.ns['_load_scene'](case)['scene'], scene)
        self.assertEqual(self.tools.ns['_load_scene']('stop_001')['scene'], 'simple')
        self.assertEqual(load_scene('stop_001', {'stop_001': VENDOR/'scenes/simple/scene.json'})['scene'], 'simple')

    def test_new_current_pose_parameter_controls_boundary_validation(self):
        action = {'name':'truck','value':.5,'unit':'scene_unit'}
        scene = self.tools.ns['_load_scene']('simple_near_001')
        current = {'location':[9.9,-6,4], 'rotation':[0,0,0]}
        self.assertTrue(self.tools.validate('simple_near_001', action, scene=scene)['ok'])
        self.assertFalse(self.tools.validate('simple_near_001', action, scene=scene, current_pose=current)['ok'])

    def test_raw_step_and_preview_validate_actual_camera_before_writing(self):
        camera = MockExecutor(self.tools, {'location':[9.9,-6,4], 'rotation':[0,0,0]}, 'unused.png', [])
        action = {'name':'truck','value':.5,'unit':'scene_unit'}
        with self.tools.transport(camera.call) as ns:
            with self.assertRaises(ns['ToolError']):
                ns['step'](action, 'simple_near_001')
            self.assertFalse(ns['preview']('simple_near_001', action)['ok'])
        self.assertFalse(any(c['tool'] in ('set_camera_pose','render_image') for c in camera.trace))

    def test_goal_current_fields_priority_and_explanation(self):
        goal = {'current_center':[.2,.4], 'current_height_ratio':.3, 'target_center':[.8,.4], 'target_height_ratio':.3}
        result = self.tools.goal_to_actions(goal, explain=True, max_actions=1)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['actions'][0]['name'], 'pan')
        same = self.tools.goal_to_actions(goal, [.8,.4], .3, explain=True)
        self.assertEqual(same['status'], 'satisfied')
        self.assertEqual(same['actions'], [])
        self.assertEqual(self.tools.goal_to_actions({'target_center':[]}, explain=True)['status'], 'invalid')
        self.assertEqual(self.tools.goal_to_actions({}, explain=True)['status'], 'unsupported')

    def test_reset_maps_cases_and_reports_legacy_fallback(self):
        calls = []
        def transport(name, args=None):
            calls.append((name, args))
            return {'ok':True}
        with self.tools.transport(transport) as ns:
            result = ns['reset']('simple_near_001', render=False)
            self.assertIsNone(result['frame'])
            self.assertIsNone(result['frame_name'])
            self.assertTrue(result['scene_loaded'])
            self.assertEqual(result['pose_source'], 'scene')
            self.assertEqual(result['scene_source'], 'manifest')
            self.assertEqual(result['case_id'], 'simple_near_001')
            self.assertEqual(result['pose'], ns['_load_scene']('simple_near_001')['start_pose'])
            self.assertEqual([c[0] for c in calls], ['set_camera_pose'])
            self.assertEqual(calls[0][1]['x'], ns['_load_scene']('simple_near_001')['start_pose']['location'][0])
            calls.clear()
            with self.assertRaises(ns['ToolError']):
                ns['reset']('D4_temp_1126', render=False)
            self.assertEqual(calls, [])
            fallback = ns['reset']('D4_temp_1126', render=False, allow_restore_pose=True)
        self.assertIsNone(fallback['frame'])
        self.assertFalse(fallback['scene_loaded'])
        self.assertEqual(fallback['pose_source'], 'restore_pose')
        self.assertEqual(fallback['scene_source'], 'missing')
        self.assertEqual(calls, [('restore_pose', {'name':'D4_temp_1126'})])

    def test_preview_score_still_uses_calling_machine_filesystem(self):
        baseline = self.tools.ns['_load_scene']('simple_near_001')['start_pose']
        camera = MockExecutor(self.tools, baseline, 'unused.png', [{'frame':'D:/Virtual_flat/hk/not-downloaded.png'}])
        target = ROOT/'test-results/camera-b4190914bef5/view-a.png'
        with self.tools.transport(camera.call) as ns:
            result = ns['preview']('simple_near_001', {'name':'pan','value':5,'unit':'degree'}, target=str(target))
        self.assertIsNotNone(result['note'])
        self.assertIsNone(result['score'])
        self.assertEqual(camera.read_pose()['location'], baseline['location'])

    def test_d4_records_are_byte_preserved_and_committed_candidates_separate(self):
        audit = read_json(ROOT/'test-results/lmh-integration-20261126/verification.json')
        for row in audit['before_files']:
            if row['path'].startswith('lmh/json/runs/'):
                moved = ROOT/row['path'].replace('lmh/json/runs/', 'lmh/runs/')
                self.assertEqual(hashlib.sha256(moved.read_bytes()).hexdigest(), row['sha256'])
        for run, candidates_count in [('D4_normal_1126',2),('D4_temp_1126',1)]:
            directory = VENDOR/'runs'/run
            events = read_lines(directory/'events.jsonl')
            candidates = read_lines(directory/'candidates.jsonl')
            trajectory = read_json(directory/'trajectory.json')
            committed = [e for e in events if e['event']=='step_committed']
            trials = [e for e in events if e['event']=='preview_candidate']
            self.assertEqual(trajectory['run_id'], run)
            self.assertEqual(len(candidates), candidates_count)
            self.assertEqual(len(trajectory['steps']), 1)
            self.assertEqual(len(committed), 1)
            for a,b in zip(candidates,trials):
                self.assertEqual(a, {k:v for k,v in b.items() if k!='event'})
            self.assertEqual(trajectory['steps'][0], {k:v for k,v in committed[0].items() if k!='event'})
            self.assertEqual(events[-1]['event'], 'finish')
            self.assertEqual(events[-1]['steps'], 1)

    def test_d4_normal_restore_evidence_and_temp_runner_scope(self):
        normal = read_lines(VENDOR/'runs/D4_normal_1126/events.jsonl')
        restored = [r['still_baseline'] for r in normal if r['event']=='preview_baseline_check']
        self.assertEqual(restored, [True,True])
        temp = read_lines(VENDOR/'runs/D4_temp_1126/events.jsonl')
        self.assertTrue(next(r for r in temp if r['event']=='runner_end')['ok'])
        self.assertTrue((VENDOR/'runs/D4_temp_1126/temp_script.py').is_file())
        # A run_id used as base_id has no mapped scene: not collision evidence.
        with self.assertRaises(self.tools.ns['ToolError']):
            self.tools.ns['_load_scene']('D4_temp_1126')
        self.assertFalse(self.tools.validate('D4_temp_1126', {'name':'truck','value':.25,'unit':'scene_unit'})['ok'])

    def test_v3_raw_contract_guards_and_deadzone(self):
        ns = self.tools.ns
        goal = {'target_center':[.8,.5], 'target_height_ratio':.5}
        for value in (1.5, 2.0, True, '2', float('inf')):
            self.assertEqual(ns['goal_to_actions'](goal, max_actions=value, explain=True)['status'], 'invalid')
        self.assertEqual(ns['goal_to_actions'](goal, max_actions=2, explain=True)['status'], 'ok')
        for center in ([True,.5], ['.5',.5], [.5,.5,.5], [float('nan'),.5]):
            self.assertEqual(ns['goal_to_actions']({'target_center':center}, explain=True)['status'], 'invalid')
        self.assertEqual(ns['goal_to_actions']({'target_center':[.52+5e-10,.5]}, explain=True)['status'], 'satisfied')
        self.assertEqual(ns['goal_to_actions']({'target_center':[.52+2e-9,.5]}, explain=True)['status'], 'ok')
        for action in ({'name':'stop'}, {'name':'truck','value':1}):
            self.assertFalse(ns['validate']('simple_near_001', action)['ok'])
            with self.assertRaises(ns['ToolError']):
                ns['apply_action'](ns['_load_scene']('simple_near_001')['start_pose'], action)

    def test_v3_render_names_paths_and_missing_path_failure(self):
        calls = []
        def transport(name, args=None):
            calls.append((name,args))
            if name == 'render_image':
                return {'path':'D:/actual/server-returned.png'}
            return {'ok':True}
        with self.tools.transport(transport) as ns:
            first = ns['reset']('simple_near_001', run_id='hk-v3')
            second = ns['reset']('simple_near_001', run_id='hk-v3')
            self.assertEqual(first['frame'], 'D:/actual/server-returned.png')
            self.assertEqual(first['frame_name'], 'hk-v3_reset_simple_near_001_0001.png')
            self.assertEqual(second['frame_name'], 'hk-v3_reset_simple_near_001_0002.png')
            self.assertEqual(first['case_id'], 'simple_near_001')
            self.assertEqual(first['run_id'], 'hk-v3')
        with self.tools.transport(lambda *args: {'ok':True}) as ns:
            with self.assertRaises(ns['ToolError']):
                ns['_render_frame']('step', filename='unique.png', output_dir='D:/Virtual_flat/hk/tests/unique')

    def test_hk_mapping_requires_available_authoritative_path(self):
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp)/'data/manifest.csv'
            manifest.parent.mkdir()
            for text in (
                'case_id,scene_config\nsimple_near_001,../scenes/simple/scene.json\n',
                'case_id,scene,scene_config,availability\nsimple_near_001,simple,../scenes/simple/scene.json,\n',
                'case_id,scene,scene_config,availability\nsimple_near_001,simple,../scenes/complex/scene.json,available\n',
            ):
                manifest.write_text(text,encoding='utf-8')
                from hk_agent.core import AgentFault
                with self.assertRaises(AgentFault):
                    load_scene('simple_near_001', {'simple_near_001':VENDOR/'scenes/simple/scene.json'}, manifest=manifest)

    def test_v31_bad_manifest_rejected_by_resolver_reset_and_validate_before_writes(self):
        ns = self.tools.ns
        case = 'simple_near_001'
        headers = ['case_id','scene','scene_config','availability']
        row = {'case_id':case,'scene':'simple','scene_config':str(VENDOR/'scenes/simple/scene.json'),'availability':'available'}
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp)/'manifest.csv'
            variants = [(name,[c for c in headers if c!=name],row) for name in headers]
            variants.append(('availability blank',headers,{**row,'availability':''}))
            for label, fields, values in variants:
                with self.subTest(variant=label):
                    with manifest.open('w',encoding='utf-8',newline='') as f:
                        writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerow(values)
                    with patch.dict(ns,{'MANIFEST_PATH':str(manifest)}), self.tools.transport(lambda *a,**k:self.fail('Bad manifest must be rejected before transport')):
                        with self.assertRaises(ns['ToolError']) as error:
                            ns['_load_scene'](case)
                        self.assertIn('availability' if label=='availability blank' else label,str(error.exception))
                        with self.assertRaises(ns['ToolError']): ns['reset'](case)
                        self.assertFalse(ns['validate'](case,{'name':'truck','value':.25,'unit':'scene_unit'})['ok'])

    def test_v32_duplicate_case_rejected_before_scene_replacement(self):
        from hk_agent.core import AgentFault
        ns=self.tools.ns
        case='simple_near_001'
        with tempfile.TemporaryDirectory() as temp:
            manifest=Path(temp)/'manifest.csv'
            with manifest.open('w',encoding='utf-8',newline='') as f:
                writer=csv.DictWriter(f,fieldnames=['case_id','scene','scene_config','availability'])
                writer.writeheader()
                for scene in ('simple','complex'):
                    writer.writerow({'case_id':case,'scene':scene,'scene_config':str(VENDOR/f'scenes/{scene}/scene.json'),'availability':'available'})
            with patch.dict(ns,{'MANIFEST_PATH':str(manifest)}), self.tools.transport(lambda *a,**k:self.fail('Duplicate case must fail before transport')):
                with self.assertRaises(ns['ToolError']) as error: ns['_load_scene'](case)
                self.assertIn(case,str(error.exception));self.assertIn(str(manifest),str(error.exception))
                with self.assertRaises(ns['ToolError']): ns['reset'](case)
                self.assertFalse(ns['validate'](case,{'name':'truck','value':.25,'unit':'scene_unit'})['ok'])
            with self.assertRaises(AgentFault) as error:
                load_scene(case,{case:VENDOR/'scenes/simple/scene.json'},manifest=manifest)
            self.assertIn(case,str(error.exception))

    def test_photography_high_level_context_preserves_history_and_real_pose_binding(self):
        """Offline transport only: exercise the reusable remote acceptance code."""
        baseline = {'location':[7.,-10.,7.], 'rotation':[1.1256586313,0.,.5793262124]}
        camera = MockExecutor(self.tools, baseline, 'unused.png', [])
        scene = {'active_camera':'HK_Stage3_Camera', 'objects':[
            {'name':'HK_Ground','type':'MESH','location':[0,0,0]},
            {'name':'HK_Red_Cube','type':'MESH','location':[-1.5,0,.8]}]}
        def transport(name, args=None):
            if name == 'get_scene_info': return scene
            if name == 'render_image': return {'path':args['output_dir']+'/'+args['filename']}
            return camera.call(name,args)
        run='lmh-photo-20261202-0000000000'
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);directory=root/'test-results'/run;directory.mkdir(parents=True)
            (root/'lmh').mkdir();(root/'lmh/agent_tools.py').write_bytes((VENDOR/'agent_tools.py').read_bytes())
            initial={'baseline':baseline,'remote_directory':'D:/Virtual_flat/hk/tests/'+run,
                     'renders':[],'stages':{'3.2':{'result':'PASS'},'3.3':{'non_render_checks':{'historical':True}}}}
            report=directory/'verification.json';report.write_text(json.dumps(initial),encoding='utf-8')
            script=runpy.run_path(str(ROOT/'scripts/verify-lmh-photography.py'))
            script['render_phase'].__globals__.update(ROOT=root,load_tools=lambda:self.tools.ns)
            with self.tools.transport(transport): script['render_phase'](run,True)
            actual=read_json(report)
            self.assertTrue(actual['stages']['3.3']['baseline_restored'])
            self.assertEqual(actual['stages']['3.3']['non_render_checks'],{'historical':True})
            self.assertEqual(len(actual['renders']),4)
            self.assertEqual(len({r['filename'] for r in actual['renders']}),4)
            for capture in actual['renders']:
                self.assertEqual(capture['pose'],capture['pose_after_render'])
            self.assertEqual(actual['stages']['3.3']['reset'][0]['reply']['scene_source'],'manifest')
            self.assertIsNone(actual['stages']['3.3']['preview_target'])
            self.assertEqual(camera.read_pose(),baseline)

    def test_logger_keeps_candidates_out_of_committed_trajectory(self):
        with tempfile.TemporaryDirectory() as directory:
            logger = self.tools.ns['RunLogger']('offline-delivery-test', base_dir=directory)
            candidate = {'location':[1,2,3], 'rotation':[.1,.2,.3]}
            committed = {'location':[4,5,6], 'rotation':[.2,.3,.4]}
            logger.record_candidate(candidate)
            logger.record_committed(committed)
            result = logger.finish()
            trajectory = read_json(Path(result['trajectory']))
            self.assertEqual([r['location'] for r in trajectory['steps']], [[4,5,6]])

    def test_reference_prototype_has_no_literal_key_and_is_not_loaded(self):
        import sys
        tree = ast.parse((VENDOR/'reference/agent_prototype.py').read_text(encoding='utf-8'))
        node = next(n for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='API_KEY' for t in n.targets))
        self.assertNotIsInstance(node.value, ast.Constant)
        self.assertNotIn('agent_prototype', sys.modules)


if __name__ == '__main__':
    unittest.main()
