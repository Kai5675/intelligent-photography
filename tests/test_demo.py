"""Demo service regression: no Gradio dependency, API, SSH or real rendering."""

import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from hk_agent.core import AgentFault
from hk_agent.demo_service import DemoController, consume, empty_view, preset


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.controller = DemoController(Path(self.temp.name)/'runs')
        self.guard = patch.object(socket, 'socket', side_effect=AssertionError('Demo tests forbid network'))
        self.guard.start()
        self.addCleanup(self.guard.stop)

    def finish(self, job, timeout=15):
        self.assertTrue(job.done.wait(timeout), 'Worker did not finish')
        job.thread.join(1)
        return json.loads((job.output/'result.json').read_text(encoding='utf-8'))

    def test_horizontal_runs_original_lmh_and_three_iterations(self):
        job = self.controller.start('owner', delay=0)
        state = self.finish(job)
        self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')
        self.assertEqual(state['iterations'], 3)
        self.assertEqual([a['action']['name'] for a in state['actions']], ['pan']*3)
        self.assertEqual(state['current']['score'], 1)
        self.assertFalse(state['photographic_success_verified'])
        self.assertEqual(state['api_requests_used'], 0)
        self.assertEqual(state['remote_connections'], 0)
        self.assertEqual(state['new_renders'], 0)
        self.assertIn('HISTORICAL', state['current']['image']['source'])
        view = consume(empty_view(), job)
        self.assertEqual(len(view['history']), 4)
        self.assertEqual(len(view['rows']), 4)
        self.assertEqual(view['rows'][-1][2:5], [0,0,0])
        self.assertIn('效果检查', '\n'.join(view['notes']))
        self.assertFalse(view['busy'])
        self.assertTrue(Path(view['result']).exists())

    def test_combined_uses_two_types(self):
        state = self.finish(self.controller.start('owner', 'combined', delay=0))
        self.assertEqual([a['action']['name'] for a in state['actions']], ['pan','dolly'])
        self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')
        self.assertGreater(state['current']['composition_error']['height_ratio'], .02)

    def test_same_image_zero_actions(self):
        state = self.finish(self.controller.start('owner', 'same', delay=0))
        self.assertEqual(state['iterations'], 0)
        self.assertEqual(state['stop_reason'], 'BASIC_COMPOSITION_SATISFIED')

    def test_failure_invalidates_image_score_and_preserves_best(self):
        job = self.controller.start('owner', 'failure', delay=0)
        state = self.finish(job)
        self.assertEqual(state['stop_reason'], 'EXECUTION_OR_IMAGE_FAILED')
        self.assertFalse(state['current']['valid'])
        self.assertIsNone(state['current']['image'])
        self.assertIsNone(state['current']['score'])
        self.assertNotEqual(state['current']['pose'], state['best']['pose'])
        view = consume(empty_view(), job)
        self.assertIsNone(view['current'])
        self.assertIsNotNone(view['best'])
        self.assertIn('无效', view['metrics'])

    def test_stalled_stops_without_fabricating_progress(self):
        state = self.finish(self.controller.start('owner', 'stalled', delay=0))
        self.assertEqual(state['stop_reason'], 'NO_IMPROVEMENT')
        self.assertEqual(state['iterations'], 3)
        self.assertEqual(state['best']['capture_id'], 'mock-0')

    def test_duplicate_start_global_mutex_and_session_ownership(self):
        job = self.controller.start('one', delay=1)
        with self.assertRaises(AgentFault) as raised:
            self.controller.start('two', delay=0)
        self.assertEqual(raised.exception.reason, 'DEMO_BUSY')
        self.assertIn('不能', self.controller.stop('two'))
        self.assertFalse(job.cancel.is_set())
        self.controller.stop('one')
        self.assertEqual(self.finish(job)['stop_reason'], 'USER_STOPPED')

    def test_stop_before_first_action_and_reset_retains_evidence(self):
        job = self.controller.start('owner', delay=1)
        with self.assertRaises(AgentFault):
            self.controller.reset('owner')
        self.controller.stop('owner')
        state = self.finish(job)
        self.assertEqual(state['iterations'], 0)
        self.assertEqual(state['stop_reason'], 'USER_STOPPED')
        original = (job.output/'result.json').read_bytes()
        self.controller.reset('owner')
        self.assertNotIn('owner', self.controller.jobs)
        self.assertEqual((job.output/'result.json').read_bytes(), original)
        self.assertEqual(self.finish(self.controller.start('owner','same',delay=0))['iterations'], 0)

    def test_stop_after_action_preserves_last_consistent_observation(self):
        job = self.controller.start('owner', delay=.4)
        while True:
            update = job.updates.get(timeout=10)
            if update['event'] == 'observation' and update['state']['iterations'] == 1:
                self.controller.stop('owner')
                break
        state = self.finish(job)
        self.assertEqual(state['iterations'], 1)
        self.assertEqual(state['stop_reason'], 'USER_STOPPED')
        self.assertTrue(state['current']['valid'])
        self.assertEqual(state['current']['capture_id'], state['actions'][0]['after']['capture_id'])

    def test_uploaded_target_is_used_not_inserted_into_replay(self):
        custom = Path(self.temp.name)/'custom.png'
        with Image.open(preset('horizontal')['target']) as image:
            image = image.convert('RGB')
            image.putpixel((0,0), (0,0,255))  # Different content, unchanged measurable subject.
            image.save(custom)
        job = self.controller.start('owner', target=str(custom), max_iterations=1, delay=0)
        state = self.finish(job)
        self.assertEqual(Path(state['demo_target_input']['source_path']).resolve(), custom.resolve())
        self.assertNotEqual(state['current']['image']['sha256'], state['target_image']['sha256'])
        self.assertEqual(Path(state['current']['image']['source_path']), Path(preset('horizontal')['frames'][0]))

    def test_bad_size_errors_before_action_and_releases_mutex(self):
        bad = Path(self.temp.name)/'small.png'
        Image.new('RGB', (64,64)).save(bad)
        job = self.controller.start('owner', target=str(bad), delay=0)
        state = self.finish(job)
        self.assertEqual(state['stop_reason'], 'INVALID_INPUT')
        self.assertEqual(state['iterations'], 0)
        self.assertIsNone(self.controller.active)
        self.assertEqual(consume(empty_view(), job)['current'], None)

    def test_unmeasurable_uploaded_subject_stops(self):
        blank = Path(self.temp.name)/'blank.png'
        Image.new('RGB', (512,512), 'white').save(blank)
        state = self.finish(self.controller.start('owner', target=str(blank), delay=0))
        self.assertEqual(state['stop_reason'], 'SUBJECT_NOT_MEASURED')
        self.assertEqual(state['iterations'], 0)

    def test_other_subject_is_not_silently_replaced(self):
        state = self.finish(self.controller.start('owner', subject='blue_sphere', delay=0))
        self.assertEqual(state['stop_reason'], 'UNSUPPORTED_FIXTURE')
        self.assertEqual(state['iterations'], 0)

    def test_requirements_and_description_are_recorded(self):
        state = self.finish(self.controller.start('owner', description='只看大小', requirements=['height_ratio'], delay=0))
        self.assertEqual(state['task_description'], '只看大小')
        self.assertEqual(state['config']['requirements'], ['height_ratio'])
        self.assertEqual(state['iterations'], 0)

    def test_zero_budget_stops_without_moving(self):
        state = self.finish(self.controller.start('owner', max_iterations=0, delay=0))
        self.assertEqual(state['stop_reason'], 'MAX_ITERATIONS')
        self.assertEqual(state['actions'], [])

    def test_invalid_inputs_never_start_worker(self):
        for fields in ({'key':'missing'}, {'max_iterations':7}, {'max_iterations':True}, {'delay':float('nan')},
                       {'requirements':[]}, {'requirements':['zoom']}, {'subject':''}):
            with self.subTest(fields=fields), self.assertRaises(AgentFault):
                self.controller.start('owner', **fields)
        self.assertIsNone(self.controller.active)

    def test_incremental_projection_does_not_duplicate_history(self):
        job = self.controller.start('owner', 'same', delay=0)
        self.finish(job)
        first = consume(empty_view('same'),job)
        second = consume(first,job)
        self.assertEqual(first,second)
        self.assertEqual(len(first['history']),1)


if __name__ == '__main__':
    unittest.main()
