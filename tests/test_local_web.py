"""Local web controller acceptance. In-memory model and camera only."""
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock

from PIL import Image

from hk_agent.core import AgentFault
from hk_agent.local_audit import BufferedResponse
from hk_agent.local_web import LocalController, choices, normalize, ready, snapshot, empty_view
from hk_agent.local_backend import digest, read
from scripts.semantic_lite import DEV


class LocalWebTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.controller = LocalController(output_root=self.base)
        self.frame = DEV/'history/images/1d245eee2f2ed6beb0b4.png'
        self.task = read(DEV/'configs/local/tasks.json')['ab']
        self.task.update(safety=read(DEV/'configs/local/ab.json'),base=str(self.base))
        self.inputs = self.task,self.task['safety'],self.frame,DEV/'configs/local'
        self.seen, self.resume = threading.Event(), threading.Event()
        self.calls = 0
        self.enterContext(patch.dict(os.environ, DASHSCOPE_API_KEY='offline-test-only',
            MCP_API_BASE='https://offline.invalid/v1',HK_BLENDER_EXE=str(self.frame)))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network')))
        for module in ['scripts.semantic_lite','hk_agent.local_web']:
            self.enterContext(patch(module+'.daily_inputs',return_value=self.inputs))
        self.enterContext(patch('hk_agent.local_backend.blender',self.fake_camera))
        self.enterContext(patch('scripts.semantic_lite.urllib.request.build_opener',return_value=Mock(open=self.respond)))

    def fake_camera(self, base, operation, request, log):
        q = read(request)
        before = q['previous']
        after = dict(before, pose=q['pose'] or before['pose'])
        rec = dict(before=before, after=after)
        if q['render']:
            path = request.parent/'current.png'
            path.write_bytes(self.frame.read_bytes())
            rec.update(image=str(path),image_sha256=digest(path),render_seconds=0)
        (request.parent/'camera.json').write_text(json.dumps(rec))
        return 0

    def respond(self, request, timeout):
        self.calls += 1
        self.seen.set()
        self.resume.wait(5)
        first = self.calls==1
        obj = dict(subject=self.task['visual_subject'], center=[.5,.5], height_ratio=.5,
                   features='test', view_angle='test', camera_height='test',fully_visible=True)
        data = dict(current=obj,target=obj,view_match='mismatched' if first else 'matched',
                    features_match=not first,confidence='high',evidence='fixture',effect='fixture',
                    orbit=dict(direction='cw' if first else 'none',degrees=100 if first else 0),
                    progress='initial' if first else 'improved',unsupported_requirements=[])
        result = dict(choices=[dict(finish_reason='stop',message=dict(content=json.dumps(data)))],
                      usage=dict(total_tokens=20))
        return BufferedResponse(json.dumps(result).encode())

    def start(self):
        return self.controller.start_local('browser','ab','semantic-lite','match_view',None,False)[0]

    def test_feedback_and_receipt(self):
        job = self.start()
        self.assertTrue(self.seen.wait(4))
        v = snapshot(empty_view(mode='live'),job)
        self.assertTrue(v['busy'])
        self.assertEqual(len(v['history']),1)
        self.resume.set()
        self.assertTrue(job.done.wait(5))
        v = snapshot(v,job)
        self.assertIn('SEMANTIC_TASK_SATISFIED',v['status'])
        self.assertEqual(len(v['history']),2)
        self.assertIn('orbit -100',v['rows'][1][1])
        self.assertIn('Token 40',v['budgets'])
        self.assertEqual(v['final'],v['current'])
        self.assertEqual(read(Path(v['result']))['stop_reason'],read(job.output/'run_result.json')['reason'])

    def test_exclusion_and_safe_stop(self):
        job = self.start()
        self.assertTrue(self.seen.wait(4))
        with self.assertRaises(AgentFault):
            self.start()
        with self.assertRaises(AgentFault):
            self.controller.reset('browser')
        self.controller.stop('other')
        self.assertFalse(job.cancel.is_set())
        self.controller.stop('browser')
        self.resume.set()
        self.assertTrue(job.done.wait(4))
        self.assertIn('USER_STOPPED',snapshot(empty_view(mode='live'),job)['status'])
        self.assertEqual(self.calls,1)
        self.controller.reset('browser')
        self.assertFalse(self.controller.jobs)

    def test_basic_upload(self):
        self.resume.set()
        args = ('browser','ab','basic','composition_only',self.frame.read_bytes())
        with self.assertRaises(AgentFault):
            self.controller.start_local(*args,False)
        job,_ = self.controller.start_local(*args,True)
        self.assertTrue(job.done.wait(5))
        self.assertIn('BASIC_COMPOSITION_SATISFIED',snapshot(empty_view(mode='live'),job)['status'])
        self.assertEqual(read(job.output/'experiment_manifest.json')['target_source'],'upload')
        self.assertEqual(self.calls,1)

    def test_fault_releases_job(self):
        with patch('hk_agent.local_web.run',side_effect=OSError('fixture')):
            job = self.start()
            self.assertTrue(job.done.wait(4))
            v = snapshot(empty_view(mode='live'),job)
            self.assertIn('LOCAL_RUN_FAILED',v['status'])
            self.assertIsNone(v['final'])
            self.assertIsNone(self.controller.active)

    def test_binding(self):
        self.assertEqual(choices('vase','basic'),['composition_only'])
        self.assertNotIn('match_view',choices('vase','semantic-lite'))
        with self.assertRaises(AgentFault):
            self.controller.start_local('browser','vase','semantic-lite','match_view',None,True)
        for raw in (b'bad',self.frame.read_bytes()):
            with self.assertRaises(AgentFault):
                normalize(raw,[512,512])
        img = BytesIO()
        Image.new('RGB',(512,512)).save(img,format='JPEG')
        self.assertTrue(normalize(img.getvalue(),[512,512]).startswith(b'\x89PNG'))
