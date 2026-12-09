"""Offline camera-response export: signed observations and actual execution."""
import runpy
import unittest
from unittest.mock import patch

from hk_agent.adapters import ROOT, LMHTools

MODULE = runpy.run_path(str(ROOT/'scripts/export-camera-response.py'))


class CameraResponseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = LMHTools().ns

    def test_signed_errors_and_zero_arrival(self):
        self.assertEqual(MODULE['signed_error']([.4, .5, .3], [.5, .4, .2]),
                         [-.09999999999999998, .09999999999999998, .09999999999999998])
        self.assertEqual(MODULE['crossings']([[.2, -.01, .1], [-.01, .01, .1], [0, 0, 0]]), [1, 1, 0])
        self.assertEqual(MODULE['crossings']([[-.01,0,.1],[0,0,.1],[.01,0,.1]]),[1,0,0])

    def test_actual_pan_across_euler_wrap_and_local_tilt(self):
        for name, amount in [('pan', 5), ('tilt', -5)]:
            before = {'location': [7, -10, 7], 'rotation': [1.1, .2, 3.13]}
            loc, rot = self.ns['apply_action'](before, {'name': name, 'value': amount, 'unit': 'degree'})
            actual, residual = MODULE['executed_amount'](self.ns, before, {'location': loc, 'rotation': rot}, name)
            self.assertAlmostEqual(actual, amount, places=10)
            self.assertLess(max(residual.values()), 1e-12)

    def test_actual_negative_dolly_at_rotated_pose(self):
        before = {'location': [7, -10, 7], 'rotation': [1.1, .2, 2]}
        loc, rot = self.ns['apply_action'](before, {'name': 'dolly', 'value': -.5, 'unit': 'scene_unit'})
        actual, residual = MODULE['executed_amount'](self.ns, before, {'location': loc, 'rotation': rot}, 'dolly')
        self.assertAlmostEqual(actual, -.5)
        self.assertLess(max(residual.values()), 1e-12)

    def test_near_zero_and_coupling_do_not_supply_reliable_gain(self):
        near = MODULE['response']([0, 0, 0], 5, 0)
        self.assertFalse(near['reliable']); self.assertIsNone(near['inverse_gain'])
        coupled = MODULE['response']([.1, .05, 0], 5, 0)
        self.assertFalse(coupled['reliable']); self.assertTrue(coupled['strong_coupling'])
        dolly = MODULE['response']([-.0009765625, 0, .0078125], .5, 2)
        self.assertTrue(dolly['low_pixel_support']); self.assertFalse(dolly['use_as_default_gain'])

    def test_size_only_stopping_is_distinct_from_full_composition_quality(self):
        metrics=MODULE['convergence_metrics']([[.10,0,.15],[.12,0,.04]],
                                               [.35,.5,.35],['height_ratio'],.05+1e-9)
        self.assertEqual(metrics['engineering_convergence_iteration'],1)
        self.assertIsNone(metrics['all_axes_v32_convergence_iteration'])
        self.assertFalse(metrics['quality_converged'])
        self.assertFalse(metrics['proposed_v33_converged'])
        near=MODULE['convergence_metrics']([[0,0,.03]],[.35,.5,.35],['height_ratio'],.05+1e-9)
        self.assertTrue(near['quality_converged'])
        self.assertFalse(near['proposed_v33_converged'])

    def test_existing_real_logs_join_after_measurements_without_network(self):
        with patch('socket.socket', side_effect=AssertionError('No network')), \
             patch('subprocess.run', side_effect=AssertionError('No subprocess')):
            data = MODULE['export'](ROOT/'test-results/loop-cd-20261203')
        self.assertEqual(len(data['actions']), 5)
        self.assertEqual(data['tasks']['C']['crossings_raw'], [1, 1, 0])
        self.assertIsNone(data['tasks']['C']['quality_convergence_iteration'])
        self.assertEqual(data['tasks']['D']['quality_convergence_iteration'], 3)
        self.assertEqual(data['actions'][1]['delta'], [-.0009765625, 0, .0078125])
        self.assertAlmostEqual(data['actions'][1]['executed_amount'], .5, places=6)

    def test_missing_final_image_is_not_an_estimated_response_or_final_quality(self):
        with patch('socket.socket',side_effect=AssertionError('No network')), \
             patch('subprocess.run',side_effect=AssertionError('No subprocess')):
            data=MODULE['export'](ROOT/'test-results/loop-ef-20261203',['E'])
        self.assertEqual(len(data['actions']),3)
        self.assertEqual(len(data['incomplete_actions']),1)
        incomplete=data['incomplete_actions'][0]
        self.assertAlmostEqual(incomplete['executed_amount'],.5,places=6)
        self.assertIsNone(incomplete['after']);self.assertIsNone(incomplete['response'])
        self.assertIsNone(data['tasks']['E']['final_signed_error'])
        self.assertIsNone(data['tasks']['E']['quality_converged'])
        self.assertFalse(data['tasks']['E']['engineering_execution_complete'])
        self.assertEqual(data['tasks']['E']['crossings_raw'],[1,0,0])
        self.assertEqual(len(data['preparation_aggregates']),1)
        aggregate=data['preparation_aggregates'][0]
        self.assertAlmostEqual(aggregate['executed_amount'],6,places=5)
        self.assertEqual(aggregate['delta'],[-.109375,.0078125,.1484375])
        self.assertTrue(aggregate['response']['strong_coupling'])


if __name__ == '__main__':
    unittest.main()
