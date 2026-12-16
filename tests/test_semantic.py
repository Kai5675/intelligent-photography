"""No network or render. Synthetic observations + real LMH over MockExecutor."""
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from hk_agent.adapters import ROOT, ImageStore, LMHTools, MockExecutor, PairAnalyzer
from hk_agent.core import Config, AgentFault
from hk_agent.semantic import SemanticAgent, SemanticModel, Task


def observation(angle=0, x=.5, **fields):
    obj = dict(subject='object', center=[.5,.5], height_ratio=.4, fully_visible=True,
               features='seam and handle', view_angle='oblique', camera_height='level')
    return dict(dict(current=dict(obj,center=[x,.5]), target=obj,
        orbit=dict(direction='none' if not angle else 'ccw' if angle>0 else 'cw', degrees=abs(angle)),
        view_match='mismatched' if angle else 'matched', features_match=not angle,
        confidence='high', evidence='feature order', effect='fixture', unsupported_requirements=[]), **fields)


class SemanticTests(unittest.TestCase):
    def setUp(self):
        guard = patch('socket.socket', side_effect=AssertionError('network forbidden'))
        guard.start()
        self.addCleanup(guard.stop)
        self.tools = LMHTools()
        self.start = dict(location=[3,2,2],rotation=[1,0,0])
        self.scene = dict(anchor=[1,2,1],orbit=dict(max_degrees=120,anchor_id='pivot'),
            start_pose=self.start,activity_bounds={k:[-6,6] for k in 'xyz'},
            obstacles=[dict(center=[1,2,1],half_size=[.3,.3,.3])])
        self.action = dict(name='orbit',value=90,unit='degree')
        self.tools.ns['_load_scene'] = lambda case:self.scene

    def go(self, *values, mode='match_view', failure=False, blocked=False, required=(), moved=False):
        p = ROOT/'test-results/camera-b4190914bef5/view-a.png'
        model = Mock()
        model.compare.side_effect = [dict(obs,progress=obs.get('progress','improved' if i else 'initial'))
                                     for i,obs in enumerate(values)]
        if blocked:
            model.ensure_available.side_effect = AgentFault('API_BUDGET_EXHAUSTED','test')
        executor = MockExecutor(self.tools,self.start,p,[{'error':'render'} if failure else {'frame':p}]*5)
        if moved:
            def change_during_analysis(*args):
                executor.pose['location'][0] += .5
                return observation(progress='initial')
            model.compare.side_effect = change_during_analysis
        with tempfile.TemporaryDirectory() as tmp:
            agent = SemanticAgent(task=Task('match',mode,required),tools=self.tools,analyzer=PairAnalyzer(model),
                executor=executor,images=ImageStore(Path(tmp)/'frames'),scene=self.scene,case_id='fixture',
                subject='object',target=p,output=tmp,config=Config(route='semantic-lite'))
            return agent.run()

    def test_decide_again_after_orbit(self):
        state = self.go(observation(-152), observation(x=.35), observation())
        self.assertEqual(state['stop_reason'],'SEMANTIC_TASK_SATISFIED')
        self.assertEqual([(a['action']['name'],a['action']['value']) for a in state['actions']],
                         [('orbit',-120), ('pan',5)])
        self.assertFalse(state['decisions'][0]['view_ok'])
        self.assertTrue(state['decisions'][0]['framed'])

    def test_zero_and_prohibitions(self):
        for obs,options,reason in [
            (observation(),{},'SEMANTIC_TASK_SATISFIED'),
            (observation(40),dict(mode='keep_view'),'VIEW_CHANGE_FORBIDDEN'),
            (observation(40),dict(mode='composition_only'),'SEMANTIC_TASK_SATISFIED'),
            (observation(features_match=False),{},'SEMANTIC_UNCERTAIN'),
            (observation(view_match='uncertain'),{},'SEMANTIC_UNCERTAIN'),
            (observation(40,confidence='low'),{},'SEMANTIC_UNCERTAIN'),
            (observation(40,orbit=dict(direction='uncertain',degrees=0)),{},'DIRECTION_UNCERTAIN'),
            (observation(40),dict(required=('exact_height',)),'UNSUPPORTED_REQUIREMENT'),
            (observation(40),dict(blocked=True),'API_BUDGET_EXHAUSTED'),
            (observation(40,orbit=dict(direction='cw',degrees=30,anchor=[0]*3)),{},'INVALID_SEMANTIC_OUTPUT')]:
            with self.subTest(reason=reason):
                result = self.go(obs,**options)
                self.assertEqual(result['stop_reason'],reason)
                self.assertFalse(result['actions'])

    def test_stale_satisfaction_and_lost_subject(self):
        state = self.go(observation(),moved=True)
        self.assertEqual(state['stop_reason'],'POSE_CHANGED_DURING_ANALYSIS')
        self.assertFalse(state['current']['valid'])
        model = object.__new__(SemanticModel)
        with patch.object(model,'_send_pair',return_value={'error':'subject_lost'}):
            with self.assertRaises(AgentFault) as exc:
                model.compare('a','b','object')
            self.assertEqual(exc.exception.reason,'SUBJECT_UNSAFE')

    def test_no_repeat(self):
        failed = self.go(observation(20), failure=True)
        self.assertEqual(failed['stop_reason'],'EXECUTION_OR_IMAGE_FAILED')
        self.assertFalse(failed['current']['valid'])
        self.assertEqual(len(failed['actions']),1)
        self.assertEqual(self.go(observation(20),observation(-20),observation(20))['stop_reason'],'OSCILLATION')
        self.assertEqual(self.go(observation(10),*[observation(10,progress='unchanged')]*2)['stop_reason'],'NO_PROGRESS')

    def test_arc(self):
        for angle in (90,-90):
            p, rot = self.tools.ns['apply_action'](self.start,dict(self.action,value=angle),self.scene)
            self.assertAlmostEqual(p[0],1)
            self.assertAlmostEqual(p[1],4 if angle>0 else 0)
            self.assertEqual(p[2],2)
            self.assertAlmostEqual(rot[0],math.atan2(2,1))
        def valid():
            return self.tools.validate('test',self.action,scene=self.scene)['ok']
        self.assertTrue(valid())
        t = math.radians(44.5)
        self.scene['obstacles'].append(dict(center=[1+2*math.cos(t),2+2*math.sin(t),2],half_size=[.00001]*3))
        self.assertFalse(valid())
        with self.assertRaises(self.tools.ns['ToolError']):
            with self.tools.transport(lambda name,args=None:self.start if name=='get_camera_pose' else self.fail(name)) as ns:
                ns['step'](self.action,base_id='test',skip_validate=True)
        self.scene['obstacles'].pop()
        self.start['location'] = [1+math.sqrt(2),2-math.sqrt(2),2]
        self.scene['activity_bounds']['x'][1] = 2.9
        self.assertFalse(valid())

    def test_invalid(self):
        for v in [True,0,.01,121,'3',math.inf,math.nan]:
            self.assertFalse(self.tools.validate('test',dict(self.action,value=v),scene=self.scene)['ok'])
        for changes in [dict(anchor=None),dict(anchor=[3,2,0]),dict(anchor=[0,0,math.nan]),
                        dict(orbit={}),dict(obstacles=[]),dict(activity_bounds={})]:
            self.assertFalse(self.tools.validate('test',self.action,scene=dict(self.scene,**changes))['ok'])
        obs = observation()
        obs['current']['fully_visible'] = False
        self.assertEqual(self.go(obs)['stop_reason'],'SUBJECT_UNSAFE')
