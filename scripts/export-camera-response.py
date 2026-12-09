"""Export measured action responses from completed Agent logs; no remote/API calls.

Never backfill the original events. Join post-action measurements by capture_id,
not the invalidated current snapshot left after baseline restoration.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hk_agent.adapters import LMHTools
from hk_agent.live import OpenCVRedFixtureMeasurement
from scripts.recorded_paths import project_file


def sha(path):
    return hashlib.sha256(project_file(path,ROOT).read_bytes()).hexdigest()


def vector(comp):
    return [*comp['center'], comp['height_ratio']]


def signed_error(target, current):
    return [t-c for t, c in zip(target, current)]


def crossings(errors):
    """Sign reversals across nonzero observations; arrival at zero alone is not crossing."""
    counts=[]
    for i in range(3):
        nonzero=[row[i] for row in errors if row[i] != 0]
        counts.append(sum(a*b < 0 for a,b in zip(nonzero,nonzero[1:])))
    return counts


def executed_amount(ns, before, after, name):
    """Recover signed execution from actual poses using LMH's XYZ convention."""
    rb = ns['_euler_to_matrix'](before['rotation'])
    ra = ns['_euler_to_matrix'](after['rotation'])
    transpose = lambda m: list(map(list, zip(*m)))
    delta = [b-a for a, b in zip(before['location'], after['location'])]
    if name in ('pan', 'tilt'):
        relative = (ns['_mat_mul'](ra, transpose(rb)) if name == 'pan'
                    else ns['_mat_mul'](transpose(rb), ra))
        radians = (math.atan2(relative[1][0], relative[0][0]) if name == 'pan'
                   else math.atan2(relative[2][1], relative[1][1]))
        expected = ns['_axis_rot'](radians, 'z' if name == 'pan' else 'x')
        return math.degrees(radians), {
            'translation_norm': math.sqrt(sum(x*x for x in delta)),
            'rotation_matrix_max_residual': max(abs(relative[i][j]-expected[i][j])
                                               for i in range(3) for j in range(3))}
    if name != 'dolly':
        raise ValueError('No measured-response projection defined for '+name)
    forward = [-rb[i][2] for i in range(3)]
    amount = sum(d*f for d, f in zip(delta, forward))
    return amount, {
        'orthogonal_translation_norm': math.sqrt(sum((d-amount*f)**2 for d, f in zip(delta, forward))),
        'rotation_matrix_max_residual': max(abs(ra[i][j]-rb[i][j]) for i in range(3) for j in range(3))}


def response(delta, amount, primary):
    if abs(amount) < 1e-9:
        return {'reliable': False, 'reason': 'No measurable executed action', 'gain': None, 'inverse_gain': None}
    gain = [x/amount for x in delta]
    # At 512px, <=1px primary response is too small for a useful inverse estimate.
    near_zero = abs(delta[primary]) <= 1/512
    coupling = any(abs(delta[i]) > max(1/512, abs(delta[primary])*.25)
                   for i in range(3) if i != primary)
    return {'gain': gain, 'inverse_gain': None if near_zero else amount/delta[primary],
            'reliable': not (near_zero or coupling), 'near_zero': near_zero,
            'strong_coupling': coupling,
            'low_pixel_support': abs(delta[primary]) <= 4/512,
            'use_as_default_gain': False,
            'scope': 'single finite-difference sample, not a globally calibrated controller'}


def convergence_metrics(errors, target, requirements, tolerance):
    """Evaluate recorded observations only; never change real stopping decisions."""
    active = [i for i in range(3) if ('center' if i < 2 else 'height_ratio') in requirements]
    first = lambda predicate: next((i for i, err in enumerate(errors) if predicate(err)), None)
    strict = lambda err: abs(err[0]) <= .02+1e-9 and abs(err[1]) <= .02+1e-9 and abs(err[2])/target[2] <= .10+1e-9
    proposed = lambda err: abs(err[0]) <= .02+1e-9 and abs(err[1]) <= .02+1e-9 and abs(err[2]) <= max(.01,.08*target[2])+1e-9
    return {'engineering_convergence_iteration': first(lambda err: all(abs(err[i]) <= tolerance for i in active)),
            'all_axes_v32_convergence_iteration': first(lambda err: all(abs(x) <= tolerance for x in err)),
            'quality_convergence_iteration': first(strict), 'quality_converged': strict(errors[-1]),
            'proposed_v33_convergence_iteration': first(proposed), 'proposed_v33_converged': proposed(errors[-1]),
            'requested_axes_v32_satisfied': all(abs(errors[-1][i]) <= tolerance for i in active),
            'all_axes_v32_satisfied': all(abs(x) <= tolerance for x in errors[-1])}


def export(root, tasks=('C', 'D')):
    root = Path(root).resolve()
    ns = LMHTools().ns  # Original local geometry helpers, transport is not invoked.
    measurement = OpenCVRedFixtureMeasurement()
    relative = lambda p: project_file(p,ROOT).resolve().relative_to(ROOT).as_posix()
    dataset = {'schema': 'HK_camera_response_v1', 'source': relative(root),
               'axes': ['cx', 'cy', 'ch'], 'error_definition': 'target-current',
               'coordinates': 'top-left origin, x right, y down, normalized',
               'pose_units': 'location scene_unit, XYZ Euler rotation radian',
               'analysis_only': True, 'new_renders': 0, 'api_requests': 0,
               'quality_reference': {'center_absolute': .02, 'height_relative': .10,
                                     'changes_agent_stopping': False},
               'tasks': {}, 'actions': [], 'incomplete_actions': [], 'preparation_aggregates': [], 'source_sha256': {}}
    experiment_file = root/'experiment.json'
    experiment = json.loads(experiment_file.read_text(encoding='utf-8'))
    dataset['source_sha256'][relative(experiment_file)] = sha(experiment_file)
    dataset['original_code_sha256'] = experiment['source_sha256']
    for task in tasks:
        result_file, events_file = root/task/'result.json', root/task/'events.jsonl'
        result = json.loads(result_file.read_text(encoding='utf-8'))
        if result['config'].get('composition_tolerance') is None:
            raise ValueError('This exporter evaluates historical v3.2 tolerance only; do not label v3.3 runs with old criteria')
        events = [json.loads(line) for line in events_file.read_text(encoding='utf-8').splitlines()]
        observed = [e for e in events if e['event'] == 'composition_evaluated']
        by_capture = {e['snapshot']['capture_id']: e for e in observed}
        if len(by_capture) != len(observed):
            raise ValueError('Duplicate composition capture_id')
        for file in (result_file, events_file, root/(task+'-config.json')):
            dataset['source_sha256'][relative(file)] = sha(file)
        target = vector(result['target_composition'])
        for event in observed:
            snapshot = event['snapshot']
            image = snapshot['image']
            if not snapshot['valid'] or sha(image['path']) != image['sha256']:
                raise ValueError('Invalid observation/image hash')
            measured = measurement.measure(project_file(image['path'],ROOT), result['subject'])
            if vector(measured) != vector(snapshot['composition']):
                raise ValueError('Image remeasurement differs from recorded composition')
        target_image = result['target_image']
        if sha(target_image['path']) != target_image['sha256']:
            raise ValueError('Target image changed')
        if vector(measurement.measure(project_file(target_image['path'],ROOT), result['subject'])) != target:
            raise ValueError('Target measurement differs')
        errors = [signed_error(target, vector(e['snapshot']['composition'])) for e in observed]
        tolerance = result['config']['composition_tolerance']+result['composition_boundary_epsilon']
        if [e['iteration'] for e in observed] != list(range(len(observed))):
            raise ValueError('Incomplete/non-sequential feedback; cannot claim convergence')
        for index, action_record in enumerate(result['actions'], 1):
            before = by_capture[action_record['before']['capture_id']]['snapshot']
            after_record=action_record.get('after') or {}
            if after_record.get('capture_id') not in by_capture:
                # Preserve execution evidence, but never invent missing image-derived measurements.
                action=action_record['action'];actual_pose=after_record.get('pose')
                amount,residual=(executed_amount(ns,before['pose'],actual_pose,action['name'])
                                 if actual_pose else (None,None))
                render=next((e for e in events if e['event']=='render_completed' and e['iteration']==index),None)
                dataset['incomplete_actions'].append({
                    'task':task,'run_id':result['run_id'],'iteration':index,
                    'status':'NO_POST_ACTION_IMAGE_FEEDBACK','action':action,
                    'requested_amount':action['value'],'executed_amount':amount,'unit':action['unit'],
                    'execution_residual':residual,'pose_before':before['pose'],'pose_after':actual_pose,
                    'before':vector(before['composition']),'target':target,
                    'error_before':signed_error(target,vector(before['composition'])),
                    'after':None,'error_after':None,'delta':None,'response':None,
                    'validation':action_record['validation'],'score_before':before['score'],'score_after':None,
                    'image_before':{'path':relative(before['image']['source_path']),'sha256':before['image']['sha256']},
                    'image_after':None,'render_evidence':render,'error':action_record.get('error'),
                    'exclusion_reason':'Execution may be confirmed, composition response cannot be estimated without new image'})
                continue
            after_event = by_capture[action_record['after']['capture_id']]
            after = after_event['snapshot']
            if before['pose'] != action_record['before']['pose'] or after['pose'] != action_record['after']['pose']:
                raise ValueError('Action/observation pose mismatch')
            action = action_record['action']
            amount, residual = executed_amount(ns, before['pose'], after['pose'], action['name'])
            if abs(amount-action['value']) > 1e-4 or any(x > 1e-5 for x in residual.values()):
                raise ValueError('Execution differs from requested single-axis action')
            current_before, current_after = vector(before['composition']), vector(after['composition'])
            delta = [b-a for a, b in zip(current_before, current_after)]
            primary = {'pan': 0, 'tilt': 1, 'dolly': 2}[action['name']]
            frames = {}
            for key, snapshot in [('before', before), ('after', after)]:
                frames[key] = {'path': relative(snapshot['image']['source_path']),
                               'sha256': snapshot['image']['sha256'], 'capture_id': snapshot['capture_id']}
            timing = next(e for e in events if e['event'] == 'render_completed' and e['capture_id'] == after['capture_id'])
            transfer = next(e['capture']['transfer'] for e in events if e['event'] == 'capture_downloaded'
                            and e['capture']['capture_id'] == after['capture_id'])
            dataset['actions'].append({
                'task': task, 'run_id': result['run_id'], 'iteration': index,
                'action': action, 'requested_amount': action['value'], 'executed_amount': amount,
                'unit': action['unit'], 'execution_residual': residual,
                'before': current_before, 'after': current_after, 'target': target,
                'error_before': signed_error(target, current_before),
                'error_after': signed_error(target, current_after), 'delta': delta,
                'pose_before': before['pose'], 'pose_after': after['pose'],
                'validation': action_record['validation'], 'score_before': before['score'], 'score_after': after['score'],
                'images': frames, 'response': response(delta, amount, primary),
                'render_call_seconds': timing['tool_seconds'],
                'transfer_seconds_including_manual_auth': transfer['seconds_including_manual_auth'],
                'analysis_seconds': after_event['analysis_seconds']})
        config = json.loads((root/(task+'-config.json')).read_text(encoding='utf-8'))
        scene_file = ROOT/config['case_scenes'][result['case_id']]
        scene = json.loads(scene_file.read_text(encoding='utf-8'))
        if task == 'D':
            target_pose = experiment['D_target_pose_before_restore']
        elif task == 'C':
            original_file = ROOT/'test-results/loop-20261203/experiment.json'
            original = json.loads(original_file.read_text(encoding='utf-8'))
            target_capture = original['target_C']['capture']
            if target_capture['transfer']['sha256'] != target_image['sha256']:
                raise ValueError('Original C target does not match retry target')
            target_pose = target_capture['pose']
            dataset['source_sha256'][relative(original_file)] = sha(original_file)
        else:
            target_pose = experiment.get(task+'_target',{}).get('accepted',{}).get('capture',{}).get('pose')
        if sha(result['lmh_source']['path']) != result['lmh_source']['sha256']:
            # Historical measurements remain inspectable after an active-version upgrade.
            # Require the exact old source bytes, rather than treating v3.3 as old evidence.
            import zipfile
            archive = ROOT/'lmh/docs/deliveries/v3.2-20261202/runtime.zip'
            if not archive.is_file():
                raise ValueError('LMH algorithm baseline archive is missing')
            with zipfile.ZipFile(archive) as saved:
                digest = hashlib.sha256(saved.read('agent_tools.py')).hexdigest()
            if digest != result['lmh_source']['sha256']:
                raise ValueError('LMH archived algorithm differs from experiment baseline')
            dataset['source_sha256'][relative(archive)] = sha(archive)
        dataset['tasks'][task] = {
            'run_id': result['run_id'], 'initial_signed_error': errors[0], 'final_signed_error': errors[-1],
            'final_relative_size_error': abs(errors[-1][2])/target[2],
            **convergence_metrics(errors,target,result['config']['requirements'],tolerance),
            'engineering_execution_complete': (len(observed)==len(result['actions'])+1 and not result['errors']
                                                and bool(result.get('restoration',{}).get('ok'))),
            'attempted_action_iterations': result['iterations'], 'stop_reason': result['stop_reason'],
            'crossings_raw': crossings(errors),
            'crossings_landing_outside_engineering_tolerance': [sum(a[i]*b[i] < 0 and abs(b[i]) > tolerance
                                                                    for a, b in zip(errors, errors[1:])) for i in range(3)],
            'validate_rejected': sum(e['event'] == 'validation' and not e['verdict']['ok'] for e in events),
            'restoration': result['restoration'],
            'replay': {'initial_pose': observed[0]['snapshot']['pose'], 'target_image': {
                'path': relative(target_image['source_path']), 'sha256': target_image['sha256']},
                'scene': scene, 'scene_config_path': relative(scene_file), 'scene_config_sha256_at_export': sha(scene_file),
                'remote_blend': 'D:/Virtual_flat/hk/tests/photo-20261124-24063744f9/scene.blend',
                'remote_blend_sha256': None, 'scene_identity_limit': 'Remote blend byte hash not captured; use recorded runtime mesh/camera checks, not byte-identical claim',
                'algorithm': result['lmh_source'], 'config': config, 'agent_limits': result['config'],
                'boundary_epsilon': result['composition_boundary_epsilon'], 'max_actions_per_call': 1,
                'step_policy': {'mode': 'fixed', 'pan_degree': 5, 'tilt_degree': 5, 'dolly_scene_unit': .5},
                'target_pose_is_not_agent_input': True}}
        dataset['tasks'][task]['evaluation_only_target_pose'] = target_pose
        dataset['tasks'][task]['complete_response_samples']=sum(row['task']==task for row in dataset['actions'])
        dataset['tasks'][task]['crossing_definition']='Sign reversals between successive nonzero errors; final zero arrival alone is not crossing'
        dataset['tasks'][task]['last_valid_signed_error']=errors[-1]
        dataset['tasks'][task]['last_valid_relative_size_error']=abs(errors[-1][2])/target[2]
        dataset['tasks'][task]['last_valid_iteration']=observed[-1]['iteration']
        dataset['tasks'][task]['current_criteria_evaluable']=len(observed)==len(result['actions'])+1 and not result['errors']
        if not dataset['tasks'][task]['current_criteria_evaluable']:
            for field in ('final_signed_error','final_relative_size_error','quality_converged','proposed_v33_converged',
                          'requested_axes_v32_satisfied','all_axes_v32_satisfied'):
                dataset['tasks'][task][field]=None
        dataset['tasks'][task]['observations'] = [
            {'iteration':e['iteration'],'current':vector(e['snapshot']['composition']),'target':target,
             'signed_error':err, 'relative_size_error':abs(err[2])/target[2],
             'score':e['snapshot']['score'],'pose':e['snapshot']['pose'],
             'image':{'path':relative(e['snapshot']['image']['source_path']),
                      'sha256':e['snapshot']['image']['sha256'],'capture_id':e['snapshot']['capture_id']},
             'best_capture_id':e['best_capture_id'],'analysis_seconds':e['analysis_seconds']}
            for e,err in zip(observed,errors)]
        if task=='E' and experiment.get('E_target',{}).get('candidates'):
            # Three target-side dolly moves have only one final image: one aggregate,
            # never three extra per-action samples or a measured final local derivative.
            preparation=experiment['E_target'];moves=preparation['actions'][:3]
            capture=preparation['candidates'][0]['capture']
            if len(moves)==3 and all(m['action']['name']=='dolly' for m in moves):
                initial=observed[0]['snapshot']
                if initial['pose'] != moves[0]['before']:
                    raise ValueError('Preparation baseline mismatch')
                if sha(capture['frame']) != capture['transfer']['sha256']:
                    raise ValueError('Preparation image changed')
                comp=measurement.measure(project_file(capture['frame'],ROOT),result['subject'])
                delta=[b-a for a,b in zip(vector(initial['composition']),vector(comp))]
                amount,residual=executed_amount(ns,initial['pose'],capture['pose'],'dolly')
                dataset['preparation_aggregates'].append({
                    'task':task,'kind':'TARGET_PREPARATION_AGGREGATE_NOT_AUTONOMOUS_SAMPLE',
                    'requested_amount':sum(m['action']['value'] for m in moves),'executed_amount':amount,
                    'unit':'scene_unit','before':vector(initial['composition']),'after':vector(comp),'delta':delta,
                    'pose_before':initial['pose'],'pose_after':capture['pose'],'execution_residual':residual,
                    'response':response(delta,amount,2),
                    'image_before':{'path':relative(initial['image']['source_path']),'sha256':initial['image']['sha256']},
                    'image_after':{'path':relative(capture['frame']),'sha256':capture['transfer']['sha256']},
                    'scope':'Average over three moves with no intermediate images; not a per-move or final near-view gain'})
    return dataset


def write_comparisons(root, data):
    """Make separate labelled contact sheets; original render pixels stay untouched."""
    from PIL import Image, ImageDraw, ImageFont
    folder=Path(root)/'comparisons';folder.mkdir(exist_ok=True)
    font=ImageFont.truetype('C:/Windows/Fonts/arial.ttf',16)
    for task, summary in data['tasks'].items():
        rows=summary['observations']
        target=summary['replay']['target_image']['path']
        items=[('TARGET',target,None)]
        best=rows[-1]['best_capture_id']
        for row in rows:
            label=f"{task}/{row['iteration']}"
            if row['iteration']==0:label+=' INITIAL'
            if row is rows[-1]:label+=(' FINAL' if summary['current_criteria_evaluable'] else ' LAST VALID')
            if row['image']['capture_id']==best:label+=' BEST'
            items.append((label,row['image']['path'],row))
        cols=min(4,len(items));w,h=284,354
        sheet=Image.new('RGB',(cols*w,math.ceil(len(items)/cols)*h),(245,245,245))
        draw=ImageDraw.Draw(sheet)
        for i,(label,path,row) in enumerate(items):
            x=(i%cols)*w;y=(i//cols)*h
            with Image.open(ROOT/path) as im:
                sheet.paste(im.convert('RGB').resize((256,256)),(x+14,y+30))
            draw.text((x+14,y+7),label,fill='black',font=font)
            if row:
                dx,dy,dh=row['signed_error']
                draw.text((x+14,y+292),f'dx={dx:+.4f} dy={dy:+.4f}',fill='black',font=font)
                draw.text((x+14,y+312),f'dh={dh:+.4f} size={row["relative_size_error"]:.1%}',fill='black',font=font)
                draw.text((x+14,y+332),f'score={row["score"]:.4f}',fill='black',font=font)
        sheet.save(folder/(task+'-comparison.png'))


def summarize_axes(datasets):
    """Local sample ranges, with duplicate starting poses counted explicitly."""
    result={}
    for name,axis in [('pan',0),('tilt',1),('dolly',2)]:
        samples=[row for dataset in datasets for row in dataset['actions'] if row['action']['name']==name]
        valid=[row for row in samples if row['response']['reliable']]
        gains=[row['response']['gain'][axis] for row in valid]
        inverse=[row['response']['inverse_gain'] for row in valid if row['response']['inverse_gain'] is not None]
        all_gains=[row['response']['gain'][axis] for row in samples if row['response']['gain'] is not None]
        all_inverse=[row['response']['inverse_gain'] for row in samples if row['response']['inverse_gain'] is not None]
        unique={json.dumps([row['pose_before'],row['requested_amount']],sort_keys=True) for row in valid}
        span=lambda values: [min(values),max(values)] if values else None
        result[name]={
            'samples':len(samples),'locally_estimable_samples':len(valid),'unique_start_pose_and_request':len(unique),
            'low_pixel_support_samples':sum(row['response'].get('low_pixel_support',False) for row in valid),
            'strong_coupling_samples':sum(row['response'].get('strong_coupling',False) for row in samples),
            'response_range':span(gains),'inverse_response_range':span(inverse),
            'observed_response_range_including_coupled':span(all_gains),
            'observed_inverse_range_including_coupled':span(all_inverse),
            'delta_ranges_all_components':[span([row['delta'][i] for row in samples]) for i in range(3)],
            'sample_ids':[f"{row['task']}/{row['iteration']}:{row['run_id']}" for row in samples],
            'missing_feedback_actions':sum(row['action']['name']==name for dataset in datasets for row in dataset.get('incomplete_actions',[])),
            'supports_global_default_gain':False}
    return result


def write_outputs(root, data):
    root = Path(root)
    (root/'camera-response.json').write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    headers = ['task', 'run_id', 'iteration', 'action', 'requested', 'executed', 'unit']
    headers += [f'{prefix}_{axis}' for prefix in ('before', 'target', 'after', 'error_before', 'error_after', 'delta') for axis in ('cx', 'cy', 'ch')]
    headers += ['gain_primary', 'inverse_gain', 'validate_ok', 'score_before', 'score_after', 'image_before', 'image_after','status']
    with (root/'camera-response.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream); writer.writerow(headers)
        for row in data['actions']:
            primary = {'pan': 0, 'tilt': 1, 'dolly': 2}[row['action']['name']]
            writer.writerow([row['task'], row['run_id'], row['iteration'], row['action']['name'], row['requested_amount'], row['executed_amount'], row['unit']]
                            + [x for field in ('before', 'target', 'after', 'error_before', 'error_after', 'delta') for x in row[field]]
                            + [row['response']['gain'][primary], row['response']['inverse_gain'], row['validation']['ok'], row['score_before'], row['score_after'], row['images']['before']['path'], row['images']['after']['path'],'COMPLETE_RESPONSE'])
        for row in data.get('incomplete_actions',[]):
            writer.writerow([row['task'],row['run_id'],row['iteration'],row['action']['name'],row['requested_amount'],row['executed_amount'],row['unit']]
                            + [x for field in ('before','target','after','error_before','error_after','delta') for x in (row[field] or [None]*3)]
                            + [None,None,row['validation']['ok'],row['score_before'],None,row['image_before']['path'],None,row['status']])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT/'test-results/loop-cd-20261203')
    parser.add_argument('--tasks', nargs='+', default=['C', 'D'])
    parser.add_argument('--comparisons', action='store_true', help='Create separate labelled contact sheets')
    parser.add_argument('--include-cd', action='store_true', help='Include prior C/D actions as referenced calibration evidence')
    args = parser.parse_args()
    data = export(args.root, args.tasks)
    if args.include_cd:
        previous=export(ROOT/'test-results/loop-cd-20261203')
        data['prior_C_D']={'source':previous['source'],'tasks':previous['tasks'],'actions':previous['actions'],
                           'source_sha256':previous['source_sha256']}
        data['axis_summary']=summarize_axes([previous,data])
    else:
        data['axis_summary']=summarize_axes([data])
    write_outputs(args.root, data)
    if args.comparisons:write_comparisons(args.root,data)
    print(f"Exported {len(data['actions'])} measured actions; no new renders/API calls.")
