"""Bounded phase5.5A experiments; real decisions stay in hk_agent."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hk_agent.__main__ import main as agent_main
from hk_agent.adapters import LMHTools
from hk_agent.core import same_pose
from hk_agent.live import LiveExecutor, SCPImages, OpenCVRedFixtureMeasurement


class ExperimentBudget:
    """Reserve before remote I/O. Failed reservations are never refunded/retried."""
    ACTION_LIMITS = {'C':3, 'D':6, 'D-target':2}
    RENDER_LIMITS = {'C':4, 'D':7, 'D-target':2}
    AUTONOMOUS_TASKS = ('C', 'D')
    TOTAL_ACTIONS, TOTAL_RENDERS = 9, 13

    def __init__(self, record, save, task):
        if task not in self.ACTION_LIMITS: raise ValueError('Unapproved task')
        self.record, self.save, self.task = record, save, task

    def reserve(self, render=False):
        ledger = self.record.setdefault('budget', {'actions':{},'renders':{}})
        key = 'renders' if render else 'actions'
        counts = ledger[key]
        limit = (self.RENDER_LIMITS if render else self.ACTION_LIMITS)[self.task]
        if counts.get(self.task,0) >= limit: raise RuntimeError('Per-task budget exhausted before I/O')
        total_render_limit=min(self.TOTAL_RENDERS,self.record.get('limits',{}).get('renders_total',self.TOTAL_RENDERS))
        if render and sum(counts.values()) >= total_render_limit: raise RuntimeError('Aggregate render limit reached')
        if not render and self.task in self.AUTONOMOUS_TASKS and sum(counts.get(k,0) for k in self.AUTONOMOUS_TASKS) >= self.TOTAL_ACTIONS:
            raise RuntimeError('Aggregate autonomous-action limit reached')
        counts[self.task] = counts.get(self.task,0)+1
        self.save()

    def reserve_action(self): self.reserve(False)
    def reserve_render(self): self.reserve(True)


class EFExperimentBudget(ExperimentBudget):
    ACTION_LIMITS = {'E':12, 'F':6, 'E-target':4, 'F-target':2}
    RENDER_LIMITS = {'E':13, 'F':7, 'E-target':2, 'F-target':2}
    AUTONOMOUS_TASKS = ('E', 'F')
    TOTAL_ACTIONS, TOTAL_RENDERS = 18, 24


def ef_target_acceptable(task, composition, baseline):
    left, top, right, bottom = composition['bounds']
    margin = min(left, top, 1-right, 1-bottom)
    dx = composition['center'][0]-baseline['center'][0]
    dy = composition['center'][1]-baseline['center'][1]
    dh = composition['height_ratio']-baseline['height_ratio']
    if task == 'E':
        accepted = .32 <= composition['height_ratio'] <= .38 and dh >= .10 and abs(dx) <= .05 and abs(dy) <= .03
    elif task == 'F':
        accepted = .15 <= abs(dy) <= .25 and abs(dx) <= .03 and abs(dh) <= .03
    else:
        raise ValueError('Unknown target task')
    return accepted and margin >= .03, {'dx':dx, 'dy':dy, 'dh':dh, 'margin':margin}


def ef_may_continue(state, rc):
    return (rc == 0 and not state.get('errors') and state.get('restoration',{}).get('ok')
            and state['stop_reason'] in {'BASIC_COMPOSITION_SATISFIED','MAX_ITERATIONS'})


def reuse_e_target(source, config):
    """Reuse a previously screened target, never its old actions or task state."""
    source=Path(source).resolve()
    original=json.loads((source/'experiment.json').read_text(encoding='utf-8'))
    accepted=original['E_target']['accepted']
    if accepted.get('accepted') is not True:
        raise RuntimeError('Prior E target was not accepted')
    from scripts.recorded_paths import project_file
    source_root = source.parent.parent if source.parent.name == 'test-results' else ROOT
    frame=project_file(accepted['capture']['frame'], source_root)
    if hashlib.sha256(frame.read_bytes()).hexdigest()!=accepted['capture']['transfer']['sha256']:
        raise RuntimeError('Reused E target hash mismatch')
    prior_config=json.loads((source/'E-config.json').read_text(encoding='utf-8'))
    for key in ('case_id','case_scenes','context','manifest','subject','live'):
        if prior_config[key]!=config[key]:raise RuntimeError('Reused E target context differs: '+key)
    for name in ('lmh/agent_tools.py','configs/hk-fixture/scenes/hk_color_geometry/scene.json',
                 'configs/hk-fixture/data/manifest.csv'):
        if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=original['source_sha256'][name]:
            raise RuntimeError('Reused E target baseline differs: '+name)
    measured=OpenCVRedFixtureMeasurement().measure(frame,config['subject'],include_bounds=True)
    if measured!=accepted['composition']:raise RuntimeError('Reused E target measurement differs')
    return {'status':'REUSED_PRIOR_TARGET','source_experiment':str(source/'experiment.json'),
            'source_experiment_sha256':hashlib.sha256((source/'experiment.json').read_bytes()).hexdigest(),
            'accepted':deepcopy(accepted),'new_target_images':0,'new_preparation_actions':0}


def run_ef(root, reuse_e_from=None):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root/'experiment.json'
    if path.exists(): raise RuntimeError('Prior E/F experiment exists; no automatic replay')
    record = {'stage':'5.5A E/F response experiment','status':'RUNNING','api_requests':0,'tasks':{},
              'limits':{'E_actions':12,'F_actions':6,'autonomous_total':18,'renders_total':24,
                        'E_target_candidates':2,'F_target_candidates':2,'E_preparation_actions':4,'F_preparation_actions':2}}
    def save():
        temporary = path.with_suffix('.json.part')
        temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
        temporary.replace(path)
    config = json.loads((ROOT/'configs/rehearsal.json').read_text(encoding='utf-8'))
    reused=reuse_e_target(reuse_e_from,config) if reuse_e_from else None
    if reused:
        record['E_target']=reused
        record['limits'].update(E_target_candidates=0,E_preparation_actions=0,renders_total=22)
    for name in ('lmh/agent_tools.py','hk_agent/core.py','hk_agent/adapters.py','hk_agent/live.py',
                 'hk_agent/__main__.py','scripts/verify-live-loop.py',
                 'configs/hk-fixture/scenes/hk_color_geometry/scene.json','configs/hk-fixture/data/manifest.csv'):
        record.setdefault('source_sha256',{})[name] = hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
    if record['source_sha256']['lmh/agent_tools.py'] != '6af1905ea82b92b7d662c4e4e8cc09a05b7aa50d622d8861fd3970a972f34c83':
        raise RuntimeError('Require frozen LMH v3.2')
    save()
    measurement = OpenCVRedFixtureMeasurement()
    # Reuse a verified baseline only for target screening; the Agent renders its own initial image.
    baseline_file = ROOT/'test-results/loop-cd-20261203/C/result.json'
    baseline_state = json.loads(baseline_file.read_text(encoding='utf-8'))
    baseline_image = baseline_state['actions'][0]['before']['image']
    if hashlib.sha256(Path(baseline_image['path']).read_bytes()).hexdigest() != baseline_image['sha256']:
        raise RuntimeError('Reference baseline image changed')
    baseline = measurement.measure(baseline_image['path'],config['subject'])
    record['baseline_reference'] = baseline_image
    save()

    def prepare(task):
        tools=LMHTools();live=config['live'];out=root/(task+'-target');out.mkdir()
        scope=EFExperimentBudget(record,save,task+'-target')
        executor=LiveExecutor(tools,context=ROOT/config['context'],case_id=config['case_id'],
            expected_camera=live['expected_camera'],expected_meshes=live['expected_meshes'],
            transfer_factory=lambda remote:SCPImages(out,remote,alias=live['ssh_alias']),budget=scope)
        executor.bind_task('hk-'+uuid.uuid4().hex[:12],config['case_id'])
        detail={'actions':[],'candidates':[],'events':[],'status':'RUNNING'}
        record[task+'_target']=detail
        def audit(event,**fields):
            detail['events'].append({'event':event,**fields});save()
        executor.audit=audit
        executor.ensure_scene()
        if not same_pose(executor.read_pose(),executor.scene['start_pose']):
            raise RuntimeError('Target preparation requires confirmed baseline')
        def move(action):
            executor.ensure_scene()
            before=executor.read_pose()
            if not same_pose(before,executor.committed_pose or executor.scene['start_pose']):
                raise RuntimeError('Unexpected camera change before target action')
            verdict=tools.validate(config['case_id'],action,scene=executor.scene,current_pose=before)
            entry={'action':action,'before':before,'validation':verdict}
            detail['actions'].append(entry);save()
            if not verdict['ok']:raise RuntimeError('Target action rejected: '+verdict['reason'])
            loc,rot=tools.ns['apply_action'](before,action);expected={'location':loc,'rotation':rot}
            scope.reserve_action()
            entry['requested']=True;save()
            with tools.transport(executor.call) as ns:ns['_set_pose'](expected)
            actual=executor.read_pose();entry['actual_pose']=actual;save()
            if not same_pose(actual,expected):raise RuntimeError('Target action readback mismatch')
            executor.committed_pose=actual
        accepted=None
        try:
            initial=([{'name':'dolly','value':2,'unit':'scene_unit'} for _ in range(3)]
                     if task=='E' else [{'name':'tilt','value':10,'unit':'degree'}])
            for action in initial:move(action)
            for index in range(1,3):
                def render(ns,filename):
                    pose=ns['get_camera_pose']()
                    reply=ns['call_tool']('render_image',{'filename':filename,'output_dir':executor.remote_directory})
                    return {'pose':pose,'frame':reply.get('path')}
                capture=executor._capture('target',render)
                comp=measurement.measure(capture['frame'],config['subject'],include_bounds=True)
                valid,difference=ef_target_acceptable(task,comp,baseline)
                candidate={'index':index,'capture':capture,'composition':comp,'difference':difference,'accepted':valid}
                detail['candidates'].append(candidate);save()
                if valid:
                    accepted=capture['frame'];detail['accepted']=candidate;detail['status']='ACCEPTED';save();break
                if index==2:break
                # At most one fixed, legal correction for target generation only; not Agent control.
                if task=='E':
                    if not .32<=comp['height_ratio']<=.38:
                        correction={'name':'dolly','value':.5 if comp['height_ratio']<.32 else -.5,'unit':'scene_unit'}
                    else:
                        correction={'name':'pan','value':-5 if difference['dx']>0 else 5,'unit':'degree'}
                else:
                    correction={'name':'tilt','value':2.5 if abs(difference['dy'])<.15 else -2.5,'unit':'degree'}
                move(correction)
            if accepted is None:raise RuntimeError(task+' target unsuitable within two candidates; stop')
        finally:
            # Read actual state once; never blindly reset an unknown camera or retry an action.
            detail['actual_pose_before_restore']=executor.read_pose()
            detail['restored_pose']=executor.restore_baseline();save()
        return accepted

    try:
        for task,limit,requirements in [('E',12,['height_ratio']),('F',6,['center'])]:
            target=reused['accepted']['capture']['frame'] if task=='E' and reused else prepare(task)
            selected=deepcopy(config);selected['target_image']=str(target)
            selected['limits']['max_iterations']=limit;selected['requirements']=requirements
            config_path=root/(task+'-config.json')
            config_path.write_text(json.dumps(selected,ensure_ascii=False,indent=2),encoding='utf-8')
            print(f'===== {task}: autonomous cap={limit}; fixed v3.2, API=0 =====',flush=True)
            rc=agent_main(['--mode','rehearsal','--allow-remote','--allow-multiround',
                          '--rehearsal-action-cap',str(limit),'--config',str(config_path),
                          '--restore-baseline','--output',str(root/task)],
                          execution_budget=EFExperimentBudget(record,save,task))
            state=json.loads((root/task/'result.json').read_text(encoding='utf-8'))
            record['tasks'][task]={'run_id':state['run_id'],'iterations':state['iterations'],
                'stop_reason':state['stop_reason'],'restoration':state.get('restoration'),
                'result_file':str(root/task/'result.json'),'api_requests':state['api_requests_used']}
            save()
            if not ef_may_continue(state,rc):
                raise RuntimeError(task+' stopped abnormally or without safe restoration; no next task')
        record['status']='E_AND_F_EXECUTED'
    except BaseException as error:
        record['status']='STOPPED_NO_AUTOMATIC_RETRY';record['error']=str(error)
        raise
    finally:
        save();print('E/F record:',path,flush=True)


def run_supplement(root):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root/'experiment.json'
    if path.exists(): raise RuntimeError('Prior C/D experiment exists; no automatic replay')
    record = {'stage':'5.5A C/D supplement','status':'RUNNING','api_requests':0,'tasks':{},
              'limits':{'C_actions':3,'D_actions':6,'autonomous_total':9,'renders_total':13,'D_target_candidates':2}}
    def save():
        temporary=path.with_suffix('.json.part')
        temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
        temporary.replace(path)
    save()
    config=json.loads((ROOT/'configs/rehearsal.json').read_text(encoding='utf-8'))
    old=json.loads((ROOT/'test-results/loop-20261203/experiment.json').read_text(encoding='utf-8'))
    def run_task(name,target,limit):
        selected=deepcopy(config);selected['target_image']=str(target);selected['limits']['max_iterations']=limit
        config_path=root/(name+'-config.json')
        config_path.write_text(json.dumps(selected,ensure_ascii=False,indent=2),encoding='utf-8')
        print(f'===== {name}: autonomous, cap={limit}; no commercial API =====',flush=True)
        rc=agent_main(['--mode','rehearsal','--allow-remote','--allow-multiround',
            '--rehearsal-action-cap',str(limit),'--config',str(config_path),
            '--restore-baseline','--output',str(root/name)],
            execution_budget=ExperimentBudget(record,save,name))
        state=json.loads((root/name/'result.json').read_text(encoding='utf-8'))
        record['tasks'][name]={'run_id':state['run_id'],'iterations':state['iterations'],
            'stop_reason':state['stop_reason'],'restoration':state.get('restoration'),
            'result_file':str(root/name/'result.json'),'api_requests':state['api_requests_used']}
        save()
        if rc or not state.get('restoration',{}).get('ok'):
            raise RuntimeError(f'{name} did not complete safely: {state["stop_reason"]}')
        return state

    try:
        from scripts.recorded_paths import project_file
        target_C=project_file(old['target_C']['capture']['frame'], ROOT)
        if hashlib.sha256(target_C.read_bytes()).hexdigest()!=old['target_C']['sha256']:
            raise RuntimeError('Original C target changed')
        c=run_task('C',target_C,3)
        if c['stop_reason']!='BASIC_COMPOSITION_SATISFIED':
            raise RuntimeError('C did not finish its autonomous feedback/stop path; D prohibited')

        # Separate target-side executor; target pose/recipe never enters task config.
        tools=LMHTools();live=config['live'];target_dir=root/'D-target';target_dir.mkdir()
        scope=ExperimentBudget(record,save,'D-target')
        executor=LiveExecutor(tools,context=ROOT/config['context'],case_id=config['case_id'],
            expected_camera=live['expected_camera'],expected_meshes=live['expected_meshes'],
            transfer_factory=lambda remote:SCPImages(target_dir,remote,alias=live['ssh_alias']),budget=scope)
        executor.bind_task('hk-'+uuid.uuid4().hex[:12],config['case_id'])
        record['D_target_events']=[]
        def target_audit(event,**fields):
            record['D_target_events'].append({'event':event,**fields})
            save()
        executor.audit=target_audit
        executor.ensure_scene()
        if not same_pose(executor.read_pose(),executor.scene['start_pose']):raise RuntimeError('Baseline not confirmed')
        measurement=OpenCVRedFixtureMeasurement()
        baseline=measurement.measure(c['actions'][0]['before']['image']['path'],'red_cube') if c['actions'] else measurement.measure(c['last_execution_observation']['image']['path'],'red_cube')
        candidates=[];record['D_target_candidates']=candidates;accepted=None
        try:
            for index,value in enumerate((15,-2.5),1):
                action={'name':'pan','value':value,'unit':'degree'}
                before=executor.read_pose();verdict=tools.validate(config['case_id'],action,scene=executor.scene,current_pose=before)
                if not verdict['ok']:raise RuntimeError(verdict['reason'])
                loc,rot=tools.ns['apply_action'](before,action);expected={'location':loc,'rotation':rot}
                scope.reserve_action()
                with tools.transport(executor.call) as ns:ns['_set_pose'](expected)
                actual=executor.read_pose()
                if not same_pose(actual,expected):raise RuntimeError('Target pose readback mismatch')
                executor.committed_pose=actual
                def render(ns,filename):
                    pose=ns['get_camera_pose']()
                    result=ns['call_tool']('render_image',{'filename':filename,'output_dir':executor.remote_directory})
                    return {'pose':pose,'frame':result.get('path')}
                capture=executor._capture('target',render)
                candidate={'index':index,'action':action,'validation':verdict,'before':before,'actual_pose':actual,'capture':capture}
                candidates.append(candidate);save()
                try:
                    composition=measurement.measure(capture['frame'],'red_cube',include_bounds=True)
                    left,top,right,bottom=composition['bounds']
                    margin=min(left,top,1-right,1-bottom)
                    errors={'horizontal':abs(composition['center'][0]-baseline['center'][0]),
                            'vertical':abs(composition['center'][1]-baseline['center'][1]),
                            'height_ratio':abs(composition['height_ratio']-baseline['height_ratio'])}
                    candidate.update(composition=composition,initial_difference=errors,subject_margin=margin)
                    valid=.20<=errors['horizontal']<=.35 and errors['vertical']<=.02 and errors['height_ratio']<=.02 and margin>=.03
                    candidate['accepted']=valid;save()
                    if valid:accepted=capture['frame'];break
                except Exception as e:
                    candidate['rejection']=str(e);save()
            if not accepted:raise RuntimeError('No suitable D target within two candidates; no autonomous D run')
        finally:
            # Restore only after an actual readback. Never replay failed actions.
            record['D_target_pose_before_restore']=executor.read_pose()
            record['D_target_restoration']=executor.restore_baseline();save()
        d=run_task('D',accepted,6)
        record['status']='C_AND_D_EXECUTED'
    except BaseException as e:
        record['status']='STOPPED_NO_AUTOMATIC_RETRY';record['error']=str(e)
        raise
    finally:
        save();print('C/D record:',path,flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', choices=['A','B','C','all'], default='all')
    parser.add_argument('--supplement-cd',action='store_true')
    parser.add_argument('--supplement-ef',action='store_true')
    parser.add_argument('--reuse-e-from',type=Path,help='Reuse accepted E target from an earlier experiment; requires --supplement-ef')
    parser.add_argument('--output-root',type=Path)
    args = parser.parse_args()
    if args.supplement_cd and args.supplement_ef:parser.error('Choose one experiment group')
    if args.reuse_e_from and not args.supplement_ef:parser.error('--reuse-e-from requires --supplement-ef')
    if args.supplement_ef:
        return run_ef(args.output_root or ROOT/'test-results/loop-ef-20261203',args.reuse_e_from)
    if args.supplement_cd:
        return run_supplement(args.output_root or ROOT/'test-results/loop-cd-20261203')
    root = ROOT/'test-results/loop-20261203'
    root.mkdir(exist_ok=True)
    path = root/'experiment.json'
    record = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
        'stage':'5.5A', 'api_requests':0, 'autonomous_action_budget':6,
        'preparation_action_budget':3, 'tasks':{}, 'status':'RUNNING'}
    config = json.loads((ROOT/'configs/rehearsal.json').read_text(encoding='utf-8'))

    def save():
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')

    def prepare():
        if record.get('target_C'):
            return record['target_C']['capture']['frame']
        out = root/'target-C'
        if out.exists():
            raise RuntimeError('Prior target preparation exists; inspect before any retry')
        out.mkdir()
        tools = LMHTools()
        live = config['live']
        executor = LiveExecutor(tools, context=ROOT/config['context'], case_id=config['case_id'],
            expected_camera=live['expected_camera'], expected_meshes=live['expected_meshes'],
            transfer_factory=lambda remote:SCPImages(out, remote, alias=live['ssh_alias']))
        executor.bind_task('hk-'+uuid.uuid4().hex[:12], config['case_id'])
        executor.ensure_scene()
        if not same_pose(executor.read_pose(), executor.scene['start_pose']):
            raise RuntimeError('Target preparation requires confirmed baseline')
        preparation = {'actions':[], 'status':'RUNNING'}
        record['preparation'] = preparation
        save()
        try:
            for action in [{'name':'pan','value':5,'unit':'degree'},
                           {'name':'dolly','value':2,'unit':'scene_unit'},
                           {'name':'dolly','value':1,'unit':'scene_unit'}]:
                before = executor.read_pose()
                verdict = tools.validate(config['case_id'], action, scene=executor.scene, current_pose=before)
                if not verdict['ok']: raise RuntimeError(verdict['reason'])
                loc, rot = tools.ns['apply_action'](before, action)
                expected = {'location':loc,'rotation':rot}
                with tools.transport(executor.call) as ns: ns['_set_pose'](expected)
                actual = executor.read_pose()
                if not same_pose(actual, expected): raise RuntimeError('Preparation readback mismatch')
                preparation['actions'].append({'action':action,'validation':verdict,'before':before,'after':actual})
                save()
            executor.committed_pose = executor.read_pose()
            def render(ns, filename):
                pose = ns['get_camera_pose']()
                reply = ns['call_tool']('render_image', {'filename':filename,'output_dir':executor.remote_directory})
                return {'pose':pose,'frame':reply.get('path')}
            capture = executor._capture('target', render)
            composition = OpenCVRedFixtureMeasurement().measure(capture['frame'],'red_cube')
            record['target_C'] = {'capture':capture,'composition':composition,
                                  'sha256':hashlib.sha256(Path(capture['frame']).read_bytes()).hexdigest()}
            preparation['status'] = 'PASS'
        except BaseException:
            preparation['status'] = 'STOPPED_NO_RETRY'
            raise
        finally:
            # Only restore after actual pose is readable; never retry preparation.
            try:
                preparation['actual_pose_before_restore'] = executor.read_pose()
                preparation['restored_pose'] = executor.restore_baseline()
            except Exception as e:
                preparation['restore_error'] = str(e)
                preparation['status'] = 'RESTORE_UNCONFIRMED'
                save()
                raise
            save()
        return record['target_C']['capture']['frame']

    try:
        for task in (['A','B','C'] if args.task=='all' else [args.task]):
            if task in record['tasks']: raise RuntimeError('Task already recorded; no automatic repeat')
            if task!='A' and ('A' not in record['tasks'] or (task=='C' and 'B' not in record['tasks'])):
                raise RuntimeError('Run the graded tasks in A, B, C order')
            target = config['target_image'] if task=='A' else (
                'test-results/lmh-photo-20261125-963ca00724/images/hk-stage53-9a91a5a3c0_preview_0001.png'
                if task=='B' else prepare())
            selected = deepcopy(config)
            selected['target_image'] = str(target)
            selected['limits']['max_iterations'] = 0 if task=='A' else 3
            task_config = root/(task+'-config.json')
            task_config.write_text(json.dumps(selected,ensure_ascii=False,indent=2),encoding='utf-8')
            print(f'===== Task {task}: autonomous Agent; password prompts are SCP only =====',flush=True)
            rc = agent_main(['--mode','rehearsal','--allow-remote','--allow-multiround',
                             '--config',str(task_config),'--restore-baseline','--output',str(root/task)])
            state = json.loads((root/task/'result.json').read_text(encoding='utf-8'))
            record['tasks'][task] = {'run_id':state['run_id'],'iterations':state['iterations'],
                'stop_reason':state['stop_reason'],'restoration':state.get('restoration'),
                'result_file':str(root/task/'result.json'),'api_requests':state['api_requests_used']}
            save()
            if rc or not state.get('restoration',{}).get('ok'):
                raise RuntimeError('Task failed or pose restore unconfirmed; stop graded execution')
            if task=='A' and (state['iterations'] or state['stop_reason']!='BASIC_COMPOSITION_SATISFIED'):
                raise RuntimeError('Same-composition task did not pass')
            if sum(t['iterations'] for t in record['tasks'].values())>6:
                raise RuntimeError('Aggregate action budget exceeded')
        record['status'] = 'ALL_TASKS_EXECUTED' if len(record['tasks'])==3 else 'PARTIAL_GRADED_EXECUTION'
    except BaseException as e:
        record['status']='STOPPED_NO_AUTOMATIC_RETRY'
        record['error']=str(e)
        raise
    finally:
        save()
        print('Experiment record:',path,flush=True)


if __name__=='__main__': main()
