"""Exercise the portable task bindings without external services."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from hk_agent.adapters import load_scene
from hk_agent.local_audit import Budget, ExperimentFault, HTTPGate, model_environment
from hk_agent.local_backend import BasicExecutor, RecordingTools, read
from scripts.semantic_lite import RecordedSemantic, run


ROOT = Path(__file__).resolve().parents[1]
CFG = ROOT/'configs/local'


class LocalDeliveryTests(unittest.TestCase):
    def test_authoritative_maps(self):
        for case, task in read(CFG/'tasks.json').items():
            with self.subTest(case=case):
                scene = load_scene(case, {case:CFG/(case+'.json')}, CFG/'data/manifest.csv')
                self.assertEqual(scene['start_pose'], task['initial_camera']['pose'])
                self.assertEqual(scene['scene'], task['scene_id'])
                self.assertNotEqual(task['visual_subject'], task['scene_id'])
                self.assertNotIn('target_pose', task)
                self.assertTrue(scene['obstacles'])
                self.assertEqual('orbit' in task['allowed_actions'], case!='vase')
                tools = RecordingTools(Mock(), Mock())
                executor = BasicExecutor(tools, Mock(), task, CFG)
                with executor.tool_context() as ns:
                    self.assertEqual(ns['_load_scene'](case), scene)
                    result = ns['validate'](case, dict(name='orbit', value=30, unit='degree'),
                                            current_pose=scene['start_pose'])
                    self.assertEqual(result['ok'], case!='vase')

    def test_daily_cannot_grant_itself_orbit(self):
        tasks = read(CFG/'tasks.json')
        tasks['ab']['allowed_actions'].remove('orbit')
        args = Mock(case='ab', strategy='semantic-lite', inspect=True, local=False, live=False, mode=None)
        with patch('scripts.semantic_lite.read', return_value=tasks), self.assertRaisesRegex(SystemExit,'permission'):
            run(args)

    def test_daily_preserves_restricted_actions(self):
        tasks = read(CFG/'tasks.json')
        tasks['vase']['allowed_actions'] = ['pan']
        args = Mock(case='vase', strategy='basic', inspect=True, local=False, live=False, mode=None)
        with patch('scripts.semantic_lite.read', return_value=tasks), patch.dict('os.environ', HK_PHOTO_ASSETS=str(CFG)):
            with self.assertRaisesRegex(SystemExit, 'Missing'):
                run(args)
        self.assertEqual(tasks['vase']['allowed_actions'], ['pan'])

    def test_no_orbit_permission(self):
        camera = Mock()
        executor = BasicExecutor(Mock(), camera, read(CFG/'tasks.json')['vase'], CFG)
        with self.assertRaises(ExperimentFault):
            executor.step({'name':'orbit'}, 'vase')
        camera.dispatch.assert_not_called()

    def test_no_real_send(self):
        budget = Budget(logical=1, sends=1, actions=0, renders=0)
        audit = Mock()
        def fixture(payload, context):
            data = dict(orbit=dict(direction='ccw', degrees=90))
            return dict(choices=[dict(finish_reason='stop', message=dict(content=json.dumps(data)))])
        gate = HTTPGate(audit, budget, fixture=fixture)
        frame = ROOT/'test-results/camera-b4190914bef5/view-a.png'
        with model_environment(False, 'qwen4-max'), patch('socket.socket',side_effect=AssertionError):
            client = RecordedSemantic(audit, gate, budget=1, permit_api=True, max_tokens=4096,
                                      request_guard=budget)
            data = client.compare(frame, frame, 'the entire blue convertible car')
        self.assertEqual(data['orbit']['degrees'], 90)
        self.assertEqual(budget.used['actual_network_sends'], 0)
        self.assertEqual(budget.used['simulated_sends'], 1)
        with self.assertRaises(ExperimentFault):
            budget.reserve_api()

    def test_history_index(self):
        root = ROOT/'history'
        records = json.loads((root/'records.js').read_text(encoding='utf8').removeprefix('const records = ').strip().removesuffix(';'))
        self.assertTrue({'basic-ab','coach-ab','semantic-ab','semantic-ba','basic-vase','semantic-vase'}
                        <= {e['id'] for e in records})
        for entry in records:
            self.assertEqual(entry['renders'],len(entry['frames']))
            for name in [entry['target']] + [f['image'] for f in entry['frames']]:
                self.assertRegex(name, r'^images/[0-9a-f]{20}\.png$')
                if 'vase' in entry['id']:
                    self.assertTrue((root/name).is_file())
