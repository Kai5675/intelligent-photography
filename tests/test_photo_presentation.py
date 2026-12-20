"""Offline presentation checks. Never start Blender, a model or the video encoder."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from hk_agent import photo_movie as movies
from hk_agent.local_web import present
from hk_agent.photo_display import describe, outcome


class PresentationTests(unittest.TestCase):
    def test_camera_directions(self):
        for name, positive, negative in [('pan','向左','向右'), ('tilt','向上','向下'),
                ('dolly','推近','拉远'), ('orbit','逆时针','顺时针')]:
            self.assertIn(positive,describe(dict(name=name,value=2)))
            self.assertIn(negative,describe(dict(name=name,value=-2)))

    def test_multiple_actions_per_capture(self):
        move = dict(name='pan',value=2)
        other = dict(name='dolly',value=.5)
        done = dict(validation={'ok':True}, action=[move,other], after=dict(valid=True,capture_id='b'))
        pending = dict(validation={'ok':True}, action=dict(name='orbit',value=-90))
        v = dict(captures=['a','b'])
        present(v,dict(actions=[done,pending],stop_reason='USER_STOPPED'))
        self.assertEqual(v['labels'],{'b':[describe(move),describe(other)]})
        self.assertNotIn('环绕',v['guide'])
        self.assertIn('用户停止',v['headline'])

    def test_outcomes(self):
        self.assertIn('成功', outcome('SEMANTIC_TASK_SATISFIED',True))
        self.assertIn('部分完成', outcome('BUDGET_EXHAUSTED',True))
        self.assertIn('失败',outcome('LOCAL_RUN_FAILED',True))

    def test_verified_source_and_cache(self):
        with self.assertRaisesRegex(ValueError,'Coach'):
            movies.history_plan(movies.history_record('coach-ab'))
        with tempfile.TemporaryDirectory() as d, patch.object(movies,'CACHE',Path(d)):
            plan={'segments':[]}
            directory = Path(d)/movies.key_for(plan)
            directory.mkdir()
            cached = directory/'motion.mp4'
            cached.write_bytes(b'cached fixture')
            with patch.object(movies.threading,'Thread',side_effect=AssertionError):
                self.assertIn('已生成', movies.generate(plan))
            self.assertEqual(cached,movies.status(plan)[1])

    def test_missing_blender_and_failed_generation(self):
        plan = dict(scene='fixture',segments=[])
        key = movies.key_for(plan)
        with tempfile.TemporaryDirectory() as d, patch.object(movies,'CACHE',Path(d)), patch.dict(movies._jobs,clear=True):
            with patch.object(movies,'available',return_value=False):
                self.assertIn('未配置',movies.generate(plan))
            with patch.dict('os.environ',HK_BLENDER_EXE='fixture'), patch.object(movies.subprocess,'run',side_effect=OSError):
                lease=Mock()
                movies._render(key,plan,lease)
            lease.close.assert_called_once()
            msg,path=movies.status(plan)
            self.assertIn('生成失败',msg)
            self.assertIsNone(path)

    def test_mismatched_endpoint(self):
        import copy
        record = copy.deepcopy(movies.history_record('semantic-ab'))
        record['frames'][-1]['camera']['pose']['location'][0] += 1
        scene=movies.read(movies.ROOT/'configs/local/ab.json')
        task=movies.read(movies.ROOT/'configs/local/tasks.json')['ab']
        task['base']='fixture'
        with patch('scripts.semantic_lite.daily_inputs',return_value=(task,scene,None,None)):
            with self.assertRaisesRegex(ValueError,'终点'):
                movies.history_plan(record)
