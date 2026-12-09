"""v3.3 numerical acceptance, separate from historical replay and live evidence."""

from copy import deepcopy
import json
from pathlib import Path
import runpy
import socket
import tempfile
import unittest
from unittest.mock import patch

from hk_agent.adapters import ROOT,LMHTools,MockExecutor,ImageStore,PairAnalyzer,load_scene
from hk_agent.core import Agent,AgentFault,Config


class Revision33Tests(unittest.TestCase):
    def setUp(self):
        self.guard=patch.object(socket,'socket',side_effect=AssertionError('No network'))
        self.guard.start();self.addCleanup(self.guard.stop)
        self.tools=LMHTools();self.raw=self.tools.ns['goal_to_actions']

    def translate(self, current=(.5,.5,.5),target=(.5,.5,.5),**kw):
        return self.raw({'target_center':list(target[:2]),'target_height_ratio':target[2]},
                        list(current[:2]),current[2],explain=True,**kw)

    def test_default_parameters_and_host_lmh_satisfied_agree(self):
        cfg=Config()
        self.assertEqual(cfg.center_tol,self.tools.ns['DEFAULT_CENTER_TOL'])
        self.assertEqual(cfg.size_tol_rel,self.tools.ns['DEFAULT_SIZE_TOL_REL'])
        self.assertEqual(cfg.size_tol_abs,self.tools.ns['DEFAULT_SIZE_TOL_ABS'])
        for th in (.05,.125,.3,.6):
            limits=cfg.composition_limits(th)
            for dx in (0,.02,.02+5e-10,.02+2e-9,.1):
                for dh in (0,limits['height_ratio'],limits['height_ratio']+5e-10,limits['height_ratio']+2e-9):
                    r=self.translate((.5,.5,th+dh),(.5+dx,.5,th))
                    expected=dx<=limits['center']+1e-9 and dh<=limits['height_ratio']+1e-9
                    self.assertEqual(r['status']=='satisfied',expected)

    def test_large_small_and_signed_pan_tilt(self):
        for axis,gain in ((0,45),(1,42)):
            for delta in (.3,.04,.021,-.04):
                target=[.5,.5,.5];target[axis]+=delta
                action=self.translate(target=target)['actions'][0]
                expected=min(5,max(1,round(abs(delta)*gain,3)))
                self.assertEqual(action['name'],'pan' if axis==0 else 'tilt')
                self.assertAlmostEqual(action['value'],expected*(1 if delta>0 else -1))
                self.assertEqual(action['unit'],'degree')

    def test_relative_size_tolerance_and_absolute_floor(self):
        self.assertEqual(self.translate((.5,.5,.28),(.5,.5,.3))['status'],'satisfied')
        self.assertEqual(self.translate((.5,.5,.27),(.5,.5,.3))['actions'][0]['name'],'dolly')
        self.assertEqual(self.translate((.5,.5,.04),(.5,.5,.05))['status'],'satisfied')
        self.assertEqual(self.translate((.5,.5,.039),(.5,.5,.05))['status'],'ok')

    def test_dolly_formula_sign_saturation_and_explicit_upper_limit(self):
        self.assertEqual(self.translate((.5,.5,.207),(.5,.5,.3535))['actions'][0]['value'],.5)
        self.assertEqual(self.translate((.5,.5,.541),(.5,.5,.5))['actions'][0]['value'],-.36)
        self.assertEqual(self.translate((.5,.5,.6),(.5,.5,.66))['actions'][0]['value'],.429)
        self.assertEqual(self.translate((.5,.5,.207),(.5,.5,.3535),step_policy={'dolly_max':2})['actions'][0]['value'],2)

    def test_rounding_bounds_minimum_and_negative_output(self):
        r=self.translate(target=(.53,.5,.5),step_policy={'pan_min':.1,'pan_max':.5006})
        self.assertEqual(r['actions'][0]['value'],.5006)
        r=self.translate(target=(.47,.5,.5),step_policy={'pan_min':.00004,'pan_max':.00006})
        self.assertEqual(r['actions'][0]['value'],-.00004)
        self.assertTrue(.00004 <= abs(r['actions'][0]['value']) <= .00006)
        self.assertNotEqual(r['actions'][0]['value'],0)

    def test_ch_boundary_depends_on_dolly_need_and_mode(self):
        self.assertEqual(self.translate((.5,.5,.019),(.5,.5,.3))['status'],'invalid')
        self.assertEqual(self.translate((.5,.5,.02),(.5,.5,.3))['status'],'ok')
        self.assertEqual(self.translate((.5,.5,.01),(.6,.5,.01))['actions'][0]['name'],'pan')
        self.assertEqual(self.translate((.5,.5,0),(.5,.5,.3),step_policy={'mode':'fixed'})['status'],'ok')

    def test_action_priority_and_positive_int_budget(self):
        r=self.translate((.5,.5,.2),(.8,.8,.4))
        self.assertEqual([a['name'] for a in r['actions']],['pan','dolly','tilt'])
        self.assertEqual(len(self.translate((.5,.5,.2),(.8,.8,.4),max_actions=1)['actions']),1)
        for value in (0,True,2.0,'2',float('inf')):
            self.assertEqual(self.translate(target=(.8,.5,.5),max_actions=value)['status'],'invalid')

    def test_illegal_tolerances_and_policy_are_invalid(self):
        for kw in ({'center_tol':True},{'center_tol':.5},{'size_tol_rel':1},{'size_tol_abs':'0.01'},
                   {'step_policy':'fixed'},{'step_policy':{'pan_min':6}},{'step_policy':{'dolly_s':1.1}},
                   {'step_policy':{'k_pan':float('nan')}}):
            self.assertEqual(self.translate(target=(.8,.5,.5),**kw)['status'],'invalid')

    def test_fixed_mode_alone_does_not_restore_legacy_tolerance(self):
        current=(.5,.5,.21484375);target=(.5,.5,.26171875)
        self.assertEqual(self.translate(current,target,step_policy={'mode':'fixed'})['status'],'ok')
        self.assertEqual(self.translate(current,target,step_policy={'mode':'fixed'},center_tol=.05,
                                        size_tol_abs=.05,size_tol_rel=0)['status'],'satisfied')

    def test_r2_rejects_underflow_and_hk_still_disallows_unreviewed_coefficients(self):
        # The vendor now rejects the original defect itself; do not expect a crash.
        raw=self.translate((.5,.5,.02),(.5,.5,.3),step_policy={'dolly_c':5e-324})
        self.assertEqual(raw['status'],'invalid');self.assertEqual(raw['actions'],[])
        self.assertIn('下溢',raw['reason'])
        result=self.tools.goal_to_actions({'target_center':[.5,.5],'target_height_ratio':.3},
                   [.5,.5],.02,step_policy={'dolly_c':5e-324})
        self.assertEqual(result['status'],'invalid');self.assertEqual(result['actions'],[])
        with self.assertRaises(AgentFault):Config(step_policy={'dolly_c':5e-324})
        with self.assertRaises(AgentFault):Config(step_policy={'dolly_max':10**400})

    def test_r2_overflow_is_invalid_instead_of_clamped_motion(self):
        result=self.translate((.5,.5,.02),(.5,.5,.3),step_policy={'dolly_c':1e-320})
        self.assertEqual(result['status'],'invalid');self.assertEqual(result['actions'],[])
        self.assertIn('非有限',result['reason'])

    def test_r2_non_explain_numeric_failures_use_tool_error(self):
        for coefficient in (5e-324,1e-320):
            with self.subTest(coefficient=coefficient),self.assertRaises(self.tools.ns['ToolError']):
                self.raw({'target_center':[.5,.5],'target_height_ratio':.3},[.5,.5],.02,
                         explain=False,step_policy={'dolly_c':coefficient})

    def test_r2_lower_ch_min_is_vendor_only_and_not_exposed_in_hk(self):
        current=(.5,.5,.005);target=(.9,.5,.02)
        self.assertEqual(self.translate(current,target)['status'],'invalid')
        allowed=self.translate(current,target,step_policy={'ch_min':.001})
        self.assertEqual(allowed['status'],'ok')
        self.assertEqual([a['name'] for a in allowed['actions']],['pan','dolly'])
        self.assertEqual(self.tools.goal_to_actions({'target_center':[.9,.5],'target_height_ratio':.02},
            [.5,.5],.005,step_policy={'ch_min':.001})['status'],'invalid')
        with self.assertRaises(AgentFault):Config(step_policy={'ch_min':.001})

    def test_previous_v33_archive_matches_delivery_baseline(self):
        import csv,hashlib,zipfile
        with (ROOT/'lmh/docs/deliveries/v3.3r2-20261209/versions.csv').open(encoding='utf-8',newline='') as file:
            entries=list(csv.DictReader(file))
        with zipfile.ZipFile(ROOT/'lmh/docs/deliveries/v3.3-20261203/runtime.zip') as archive:
            self.assertEqual(set(archive.namelist()),{e['target_path'] for e in entries})
            for entry in entries:
                self.assertEqual(hashlib.sha256(archive.read(entry['target_path'])).hexdigest(),entry['v3_3_sha256'])

    def test_four_group_historical_numerical_comparison(self):
        evaluate=runpy.run_path(str(ROOT/'scripts/verify-lmh-policy.py'))['evaluate']
        data=evaluate()
        self.assertEqual(data['sample_count'],17)
        self.assertTrue(data['e_g1_g2_same_actions'])
        self.assertTrue(all(r['v3_2_fixed_compatibility'] for r in data['samples']))
        c=data['final_historical_states']['C']['results']
        self.assertEqual(c['G1']['status'],'satisfied')
        self.assertEqual(c['G4']['actions'][0]['name'],'dolly')

    def test_requirements_scope_and_shared_host_stopping(self):
        # Explicit synthetic observations test orchestration, not physical image response.
        scene=load_scene('simple_near_001',{'simple_near_001':ROOT/'lmh/scenes/simple/scene.json'})
        image=ROOT/'test-results/camera-b4190914bef5/view-a.png'
        measurement={'current':{'subject':'red_cube','center':[.3,.5],'height_ratio':.2},
                     'target':{'subject':'red_cube','center':[.6,.5],'height_ratio':.2},
                     'unsupported_requirements':[],'source':'explicit_synthetic_numeric_test'}
        class Model:
            def compare(self,*args):return deepcopy(measurement)
        with tempfile.TemporaryDirectory() as temp:
            for requirements,reason in ((['height_ratio'],'BASIC_COMPOSITION_SATISFIED'),(['center'],'MAX_ITERATIONS')):
                output=Path(temp)/reason
                agent=Agent(tools=self.tools,analyzer=PairAnalyzer(Model()),
                    executor=MockExecutor(self.tools,scene['start_pose'],image,[]),images=ImageStore(output/'frames'),
                    scene=scene,case_id='simple_near_001',subject='red_cube',target=image,output=output,
                    config=Config(max_iterations=0,requirements=requirements))
                self.assertEqual(agent.run()['stop_reason'],reason)

    def test_legacy_alias_is_explicit_and_conflicts_rejected(self):
        old=Config(composition_tolerance=.05)
        self.assertEqual(old.composition_limits(.2),{'center':.05,'height_ratio':.05})
        self.assertEqual(old.step_policy['mode'],'adaptive')
        with self.assertRaises(AgentFault):Config(composition_tolerance=.05,center_tol=.03)
        with self.assertRaises(AgentFault):Config(step_policy={'mode':'fixed','dolly_max':1.0})

    def test_archived_source_restores_only_with_explicit_legacy_controls(self):
        import zipfile
        with tempfile.TemporaryDirectory() as temp,zipfile.ZipFile(ROOT/'lmh/docs/deliveries/v3.2-20261202/runtime.zip') as archive:
            path=Path(temp)/'agent_tools.py';path.write_bytes(archive.read('agent_tools.py'))
            tools=LMHTools(path)
            request={'target_center':[.6,.5],'target_height_ratio':.5}
            self.assertEqual(tools.goal_to_actions(request,[.5,.5],.5,**Config().translator_options())['status'],'invalid')
            legacy=Config(center_tol=.05,size_tol_rel=0,size_tol_abs=.05,step_policy={'mode':'fixed'})
            self.assertEqual(tools.goal_to_actions(request,[.5,.5],.5,**legacy.translator_options())['actions'][0]['value'],5)


if __name__=='__main__':unittest.main()
