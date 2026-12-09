"""Incremental LMH regression; --live uses only the existing HK HTTP chain.

Results extend the accepted stage-3 record. Offline preview/step checks use an
explicit in-memory transport double and never count as remote/render acceptance.
"""

import argparse
import ast
import hashlib
import json
import math
from pathlib import Path
import runpy
import sys
from datetime import datetime, timezone

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
RUN = 'lmh-photo-20261125-963ca00724'


def rotate(v, axis, angle):
    c, s = math.cos(angle), math.sin(angle)
    cross = [axis[1]*v[2]-axis[2]*v[1], axis[2]*v[0]-axis[0]*v[2], axis[0]*v[1]-axis[1]*v[0]]
    dot = sum(a*b for a, b in zip(axis, v))
    return [v[i]*c+cross[i]*s+axis[i]*dot*(1-c) for i in range(3)]


def basis(rot):
    out = []
    for v in ([1., 0., 0.], [0., 1., 0.], [0., 0., 1.]):
        for axis, angle in zip(([1, 0, 0], [0, 1, 0], [0, 0, 1]), rot):
            v = rotate(v, axis, angle)
        out.append(v)
    return out


def close(a, b):
    return len(a) == len(b) and all(abs(x-y) < 2e-5 for x, y in zip(a, b))


def pose_close(a, b):
    return close(a['location'], b['location']) and all(close(x, y) for x, y in zip(basis(a['rotation']), basis(b['rotation'])))


def main(live=False, stage='3.4', numeric_only=False):
    m = runpy.run_path(str(ROOT/'lmh/agent_tools.py'))['call_tool'].__globals__
    record = ROOT/'test-results'/RUN/'verification.json'
    data = json.loads(record.read_text(encoding='utf-8'))
    previous = data['stages'].get(stage, {})
    result = {'mode': 'local deterministic checks; live only with --live', 'checks': [], 'limitations': {}}
    if 'live' in previous:
        result['live'] = previous['live']
    if previous:
        result['previous_attempts'] = previous.get('previous_attempts', []) + [
            {k: v for k, v in previous.items() if k != 'previous_attempts'}]
    result['started_utc'] = datetime.now(timezone.utc).isoformat()
    data['stages'][stage] = result
    files = ['agent_tools.py', 'interfaces/tools.json', 'interfaces/tools.zh.json',
             'scenes/simple/scene.json', 'scenes/complex/scene.json', 'data/manifest.csv',
             'transport/blender_mcp_tcp_v2.py', 'transport/blender_mcp_bridge.py']
    result['loaded_source'] = str(ROOT/'lmh/agent_tools.py')
    result['sha256'] = {n: hashlib.sha256((ROOT/'lmh'/n).read_bytes()).hexdigest() for n in files}
    scene = json.loads((ROOT/'lmh/scenes/simple/scene.json').read_text(encoding='utf-8'))
    def check(name, condition, detail=None):
        result['checks'].append({'name': name, 'pass': bool(condition), 'detail': detail})
        if not condition:
            raise AssertionError(name)
    def save():
        record.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        # Independent Rodrigues-vector oracle, including nonzero roll and pitch.
        samples = []
        for rot in ([1.1256586313, 0, .5793262124], [1.1256586313, 0, .5793262124+math.pi/2], [.7, .3, -.8]):
            p = {'location': [7., -10., 7.], 'rotation': list(rot)}
            axes = basis(rot)
            for name in ('truck', 'dolly', 'tilt', 'pan', 'pedestal'):
                for sign in (-1, 1):
                    angle = math.radians(sign*5)
                    a = {'name': name, 'value': sign*(5 if name in ('pan', 'tilt') else .25), 'unit': 'degree' if name in ('pan', 'tilt') else 'scene_unit'}
                    loc, outrot = m['apply_action'](p, a)
                    if name in ('truck', 'dolly', 'pedestal'):
                        direction = axes[0] if name == 'truck' else ([-x for x in axes[2]] if name == 'dolly' else [0, 0, 1])
                        ok = close(loc, [p['location'][i]+a['value']*direction[i] for i in range(3)]) and pose_close({'location': loc, 'rotation': outrot}, {'location': loc, 'rotation': rot})
                    else:
                        axis = axes[0] if name == 'tilt' else [0, 0, 1]
                        expected = [rotate(v, axis, angle) for v in axes]
                        ok = close(loc, p['location']) and all(close(x, y) for x, y in zip(basis(outrot), expected))
                    check('numeric_'+name+'_'+str(len(samples)), ok)
                    samples.append({'before': p, 'action': a, 'after': {'location': loc, 'rotation': outrot}})
        result['numeric_samples'] = samples
        # Reproduce the five delivered CLI validate cases, not inferred replacements.
        tree = ast.parse((ROOT/'lmh/agent_tools.py').read_text(encoding='utf-8-sig'))
        assignment = next(n for n in ast.walk(tree) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'tests' for t in n.targets))
        for item, expected in zip(ast.literal_eval(assignment.value), [True, False, False, False, False]):
            label, cid, action, *sc = item
            reply = m['validate'](cid, action, scene=sc[0] if sc else {})
            check('validate_'+label, reply['ok'] == expected, reply)
        goal = m['goal_to_actions']
        scenarios = [
            ('stop', {'target_center': [.5, .5], 'target_height_ratio': .5}, []),
            ('right', {'target_center': [.7, .5]}, [('pan', 5)]),
            ('left', {'target_center': [.3, .5]}, [('pan', -5)]),
            ('vertical_positive', {'target_center': [.5, .7]}, [('tilt', 5)]),
            ('vertical_negative', {'target_center': [.5, .3]}, [('tilt', -5)]),
            ('larger', {'target_height_ratio': .8}, [('dolly', .5)]),
            ('smaller', {'target_height_ratio': .2}, [('dolly', -.5)]),
            ('combined', {'target_center': [.8, .8], 'target_height_ratio': .9}, [('pan', 5), ('dolly', .5), ('tilt', 5)]),
            ('small', {'target_center': [.51, .49], 'target_height_ratio': .52}, []),
            ('large', {'target_center': [1, 0], 'target_height_ratio': 1}, [('pan', 5), ('dolly', .5), ('tilt', -5)]),
        ]
        result['goals'] = []
        for name, g, expected in scenarios:
            actions = goal(g)
            check('goal_'+name, [(a['name'], a['value']) for a in actions] == expected)
            check('goal_validate_'+name, all(m['validate']('hk_revision', a, scene={'max_step': scene['max_step']})['ok'] for a in actions))
            result['goals'].append({'name': name, 'input': g, 'actions': actions})
        check('max_actions_one', len(goal(scenarios[7][1], max_actions=1)) == 1)
        full_goal = {'subject': 'cube', 'target_center': [.7, .7], 'target_height_ratio': .8, 'view_angle': 'front_right', 'camera_height': 'slightly_above_subject'}
        check('predict_output_shape', len(goal(m['_check_goal'](dict(full_goal)))) == 3)
        probes = {
            'missing_fields': lambda: goal({}),
            'nonfinite': lambda: goal({'target_center': [float('nan'), .5]}),
            'infinite': lambda: goal({'target_height_ratio': float('inf')}),
            'out_of_range': lambda: goal({'target_center': [3, .5]}),
            'malformed_center': lambda: goal({'target_center': []}),
            'bad_current_center': lambda: goal({}, current_center=[.5]),
            'bad_goal_type': lambda: goal([]),
            'unsupported_view': lambda: goal({'view_angle': 'unsupported'}),
            'unsupported_height': lambda: goal({'camera_height': 'unsupported'}),
            'unsupported_focal_length': lambda: goal({'focal_length_mm': 200}),
            'zero_max_actions': lambda: goal(scenarios[7][1], max_actions=0),
            'negative_max_actions': lambda: goal(scenarios[7][1], max_actions=-1),
            'boundary_exact': lambda: goal({'target_center': [.55, .5]}),
            'boundary_below': lambda: goal({'target_center': [.55-1e-9, .5]}),
            'boundary_above': lambda: goal({'target_center': [.55+1e-9, .5]}),
            'stop_apply_action': lambda: m['apply_action'](data['baseline'], {'name': 'stop'}),
            'omitted_move_unit': lambda: m['apply_action']({'location': [0, 0, 0], 'rotation': [0, 0, 0]}, {'name': 'truck', 'value': 1}),
            'explicit_move_unit': lambda: m['apply_action']({'location': [0, 0, 0], 'rotation': [0, 0, 0]}, {'name': 'truck', 'value': 1, 'unit': 'scene_unit'}),
            'ignored_scene_max_step': lambda: goal({'target_center': [1, .5]}),
        }
        for name, fn in probes.items():
            try: outcome = {'return': fn()}
            except Exception as e: outcome = {'error_type': type(e).__name__, 'error': str(e)}
            result['limitations'][name] = outcome
        result['scene_lookup'] = {'delivered': str(ROOT/'lmh/scenes/simple/scene.json'), 'default_lookup_exists': (ROOT/'lmh/scenes/simple/scene.json').exists(), 'explicit_scene_validate': True}
        # A geometric projection check, not a rendered-image result. Here image
        # coordinates explicitly use top-left origin (positive y downward).
        projections = []
        origin = {'location': [0, 0, 0], 'rotation': [math.pi/2, 0, 0]}
        for name, component in [('pan', 0), ('tilt', 1)]:
            loc, rot = m['apply_action'](origin, {'name': name, 'value': 5, 'unit': 'degree'})
            axes = basis(rot)
            point = [0, 10, 0]
            camera = [sum(point[i]*a[i] for i in range(3)) for a in axes]
            pixel_offset = [camera[0]/(-camera[2]), -camera[1]/(-camera[2])]
            check('projection_'+name+'_positive_image_coordinate', pixel_offset[component] > 0)
            projections.append({'action': name+' +5 degree', 'offset_in_normalized_camera_plane': pixel_offset})
        result['projection_only'] = {'image_origin': 'top-left, positive Y down; LMH confirmed 2026-11-26', 'cases': projections, 'real_render': False}
        limited = goal({'target_center': [1, .5]})[0]
        result['limitations']['ignored_scene_max_step']['validate_with_degree_limit_1'] = m['validate']('hk_revision', limited, scene={'max_step': {'degree': 1}})
        # No network or rendering: real high-level code, explicit transport double.
        original = m['call_tool']
        baseline = json.loads(json.dumps(data['baseline']))
        state = {'pose': baseline, 'renders': 0}
        def fake(name, args=None):
            args = args or {}
            if name == 'get_camera_pose': return json.loads(json.dumps(state['pose']))
            if name == 'set_camera_pose':
                state['pose'] = {'location': [args[k] for k in ('x', 'y', 'z')], 'rotation': [args[k] for k in ('rx', 'ry', 'rz')]}
                return {'ok': True}
            if name == 'render_image':
                state['renders'] += 1
                return {'path': 'SIMULATED_NO_IMAGE/'+args['filename']}
            raise AssertionError(name)
        m['call_tool'] = fake
        try:
            for action in goal(full_goal):
                before = fake('get_camera_pose')
                loc, rot = m['apply_action'](before, action)
                expected = {'location': loc, 'rotation': rot}
                preview = m['preview']('simple_near_001', action, target=None)
                check('simulated_preview_'+action['name'], pose_close(preview['pose'], expected) and pose_close(fake('get_camera_pose'), before))
                step = m['step'](action, 'simple_near_001')
                check('simulated_step_'+action['name'], pose_close(step['pose'], expected) and pose_close(fake('get_camera_pose'), expected))
            result['simulated_chain'] = {'result': 'PASS', 'render_calls_simulated': state['renders'], 'real_images': 0}
        finally:
            m['call_tool'] = original
        if live:
            m['MCP_TIMEOUT'] = 5
            # The first call is read-only. No writes if HK identity is uncertain.
            try:
                info = original('get_scene_info')
                if info.get('active_camera') != 'HK_Stage3_Camera':
                    raise RuntimeError('Not the retained HK test camera; no writes allowed')
                baseline = m['get_camera_pose']()
            except Exception as e:
                result['live'] = {'result': 'BLOCKED_BEFORE_WRITES', 'error': str(e)}
            else:
                result['live'] = {'result': 'RUNNING', 'baseline': baseline, 'actions': []}
                save()
                # Every write is followed by a read. Any uncertain state stops.
                for sample in samples[:20]:
                    origin = {'location': baseline['location'], 'rotation': sample['before']['rotation']}
                    m['_set_pose'](origin)
                    if not pose_close(m['get_camera_pose'](), origin): raise RuntimeError('Origin readback mismatch')
                    loc, rot = m['apply_action'](origin, sample['action'])
                    expected = {'location': loc, 'rotation': rot}
                    m['_set_pose'](expected)
                    actual = m['get_camera_pose']()
                    if not pose_close(actual, expected): raise RuntimeError('Action readback mismatch; no blind restore')
                    result['live']['actions'].append({'action': sample['action'], 'before': origin, 'actual': actual})
                    save()
                    m['_set_pose'](baseline)
                    if not pose_close(m['get_camera_pose'](), baseline):
                        raise RuntimeError('Per-action baseline restore failed; stop')
                    result['live']['actions'][-1]['baseline_restored'] = True
                    save()
                m['_set_pose'](baseline)
                check('live_baseline_restored', pose_close(m['get_camera_pose'](), baseline))
                if numeric_only:
                    result['live']['result'] = 'NUMERIC_PASS_RENDER_NOT_ATTEMPTED'
                    result['result'] = 'LOCAL_AND_REMOTE_NUMERIC_PASS'
                    return
                # Test real camera effects of high-level functions, but explicitly
                # replace the render call with a local ToolError to avoid GPU use.
                def no_render(name, args=None):
                    if name == 'render_image':
                        raise m['ToolError']('HK regression: rendering intentionally disabled')
                    return original(name, args)
                m['call_tool'] = no_render
                try:
                    result['live']['goal_chain_without_render'] = []
                    for action in goal(full_goal):
                        before = m['get_camera_pose']()
                        loc, rot = m['apply_action'](before, action)
                        expected = {'location': loc, 'rotation': rot}
                        preview = m['preview']('simple_near_001', action)
                        check('live_preview_restore_'+action['name'], preview.get('ok') is False and pose_close(m['get_camera_pose'](), before))
                        try:
                            m['step'](action, 'simple_near_001')
                        except m['ToolError'] as e:
                            step_error = str(e)
                        else:
                            raise RuntimeError('Expected explicit render suppression')
                        actual = m['get_camera_pose']()
                        check('live_step_commit_before_render_'+action['name'], pose_close(actual, expected))
                        result['live']['goal_chain_without_render'].append({'action': action, 'preview': preview, 'step_error': step_error, 'actual': actual})
                        m['_set_pose'](baseline)
                        if not pose_close(m['get_camera_pose'](), baseline): raise RuntimeError('Explicit restore failed; stop')
                finally:
                    m['call_tool'] = original
                result['live']['result'] = 'NUMERIC_PASS_RENDER_NOT_ATTEMPTED'
        result['result'] = 'LOCAL_CHECKS_PASS_WITH_RECORDED_INTERFACE_GAPS'
    except Exception as e:
        result['result'] = 'STOPPED_NO_AUTOMATIC_WRITE_RETRY'
        result['error'] = f'{type(e).__name__}: {e}'
        if live and result.get('live', {}).get('result') == 'RUNNING':
            # A failed write may already have changed the camera. Read once,
            # record the actual state, and never restore an uncertain state.
            try:
                result['live']['pose_after_failure'] = m['get_camera_pose']()
            except Exception as read_error:
                result['live']['pose_after_failure'] = None
                result['live']['readback_error'] = str(read_error)
            result['live']['result'] = 'STOPPED_NO_AUTOMATIC_WRITE_RETRY'
        raise
    finally:
        save()
        print(json.dumps({'result': result.get('result'), 'checks': len(result['checks']), 'live': result.get('live', 'NOT_REQUESTED'), 'record': str(record)}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--stage', default='3.4', choices=['3.4', '5.3.2'],
                        help='Keep new remote evidence separate from accepted history.')
    parser.add_argument('--numeric-only', action='store_true',
                        help='Stop after numeric readback; do not use another scene mapping for high-level tests.')
    args = parser.parse_args()
    main(args.live, args.stage, args.numeric_only)
