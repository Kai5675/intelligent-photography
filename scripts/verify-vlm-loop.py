"""Bounded 5.5B A/D/C experiment; no OpenCV input to the autonomous Agent."""
import argparse
import csv
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys
import time

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from hk_agent.__main__ import main as agent_main
from hk_agent.core import AgentFault


class LiveVLMBudget:
    """Persist each reservation before external I/O; failed calls consume budget."""
    LIMITS={'A':(1,0),'D':(5,4),'C':(4,3)}

    def __init__(self,record,save,task):
        if task not in self.LIMITS:raise ValueError('Unknown task')
        self.record,self.save,self.task=record,save,task

    def counts(self,kind):
        return self.record.setdefault('budget',{}).setdefault(kind,{})

    def caps(self):
        return self.record.get('task_limits',{}).get(self.task,self.LIMITS[self.task])

    def ensure_api_available(self):
        counts=self.counts('api_requests')
        spent=self.record.get('previous_spend',{}).get('api_requests',0)
        if counts.get(self.task,0)>=self.caps()[0] or spent+sum(counts.values())>=10:
            raise AgentFault('API_BUDGET_EXHAUSTED','No request capacity for further feedback')

    def reserve_api(self):
        self.ensure_api_available()
        counts=self.counts('api_requests');counts[self.task]=counts.get(self.task,0)+1;self.save()

    def reserve_action(self):
        self.ensure_api_available()
        counts=self.counts('actions')
        spent=self.record.get('previous_spend',{}).get('actions',0)
        if counts.get(self.task,0)>=self.caps()[1] or spent+sum(counts.values())>=7:
            raise AgentFault('ACTION_BUDGET_EXHAUSTED','No additional real motion authorized')
        counts[self.task]=counts.get(self.task,0)+1;self.save()

    def reserve_render(self):
        counts=self.counts('renders')
        if counts.get(self.task,0)>=self.caps()[1]+1 or sum(counts.values())>=self.record.get('limits',{}).get('renders',10):
            raise AgentFault('RENDER_BUDGET_EXHAUSTED','No additional render authorized')
        counts[self.task]=counts.get(self.task,0)+1;self.save()


def can_continue(task,state,rc):
    benign=all(e.get('reason')=='API_BUDGET_EXHAUSTED' for e in state.get('errors',[]))
    safe=(benign and state.get('restoration',{}).get('ok') and rc==0)
    if task=='A':return safe and state['iterations']==0 and state['stop_reason']=='BASIC_COMPOSITION_SATISFIED'
    return safe and state['stop_reason'] in {'BASIC_COMPOSITION_SATISFIED','MAX_ITERATIONS','NO_IMPROVEMENT','API_BUDGET_EXHAUSTED'}


def retry_plan(prior):
    if prior.get('status')=='RUNNING':raise RuntimeError('Prior experiment is still running')
    passed=prior.get('tasks',{}).get('A') or prior.get('passed_A')
    if not passed or passed['stop_reason']!='BASIC_COMPOSITION_SATISFIED' or passed['actions']!=0 or not passed.get('restoration',{}).get('ok'):
        raise RuntimeError('Retry D/C requires prior safe A pass')
    previous={kind:prior.get('previous_spend',{}).get(kind,0)+sum(prior.get('budget',{}).get(kind,{}).values())
              for kind in ('api_requests','actions')}
    available_api=10-previous['api_requests'];available_actions=7-previous['actions']
    if available_api<2 or available_actions<1:
        raise RuntimeError('Original stage budget cannot fund another motion-feedback cycle; new budget approval required')
    d_actions=min(3,available_actions,max(0,available_api-2))
    return previous,{'D':[d_actions+1,d_actions]},passed


def evaluate(root):
    """Post-run independent measurement only. Never feeds back into Agent state."""
    from hk_agent.live import OpenCVRedFixtureMeasurement
    root=Path(root).resolve();path=root/'experiment.json'
    record=json.loads(path.read_text(encoding='utf-8'))
    detector=OpenCVRedFixtureMeasurement()
    error=lambda t,c:[a-b for a,b in zip(t,c)]
    vec=lambda c:[*c['center'],c['height_ratio']]
    criteria=lambda e,t:{'v32':all(abs(x)<=.05+1e-9 for x in e),
                         'strict':abs(e[0])<=.02+1e-9 and abs(e[1])<=.02+1e-9 and abs(e[2])/t[2]<=.10+1e-9}
    rows=[];sheets={'tasks':{}}
    counts={'render_completed':0,'capture_downloaded':0,'transfer_failed':0}
    tokens={'prompt_tokens':0,'completion_tokens':0,'total_tokens':0};api_seconds=0.;responses=0
    prior=json.loads((ROOT/'test-results/loop-cd-20261203/experiment.json').read_text(encoding='utf-8'))
    def timings(events):
        return {'api_seconds':round(sum(e.get('seconds',0) for e in events if e['event'] in ('api_response','api_error')),4),
                'render_tool_seconds':round(sum(e['tool_seconds'] for e in events if e['event']=='render_completed'),4),
                'transfer_seconds_including_manual_auth':round(sum(e['capture']['transfer']['seconds_including_manual_auth']
                    for e in events if e['event']=='capture_downloaded'),4),
                'control_analysis_seconds':round(sum(e['seconds'] for e in events if e['event']=='analysis'),4)}
    for task in ('A','D','C'):
        result_path=root/task/'result.json'
        if not result_path.exists():continue
        state=json.loads(result_path.read_text(encoding='utf-8'))
        events=[json.loads(line) for line in (root/task/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        for event in events:
            if event['event'] in counts:counts[event['event']]+=1
            if event['event']=='api_response':
                responses+=1;api_seconds+=event['seconds']
                for name in tokens:tokens[name]+=(event.get('usage') or {}).get(name,0)
        observations=[]
        measurements={event['snapshot']['capture_id']:event for event in events if event['event']=='composition_evaluated'}
        for event in events:
            if event['event']!='observation':continue
            s=event['snapshot'];analysis=measurements.get(s['capture_id'])
            vcurrent=vec(analysis['snapshot']['composition']) if analysis else None
            vtarget=vec(analysis['target']) if analysis else None
            measured_at=time.monotonic()
            cvcurrent=vec(detector.measure(s['image']['path'],state['subject']))
            cvtarget=vec(detector.measure(state['target_image']['path'],state['subject']))
            measurement_seconds=time.monotonic()-measured_at
            with_image=hashlib.sha256(Path(s['image']['path']).read_bytes()).hexdigest()==s['image']['sha256']
            if not with_image:raise RuntimeError('Measured image hash mismatch')
            ve=error(vtarget,vcurrent) if analysis else None
            ce=error(cvtarget,cvcurrent)
            row={'task':task,'iteration':event['iteration'],'capture_id':s['capture_id'],
                 'vlm_current':vcurrent,'vlm_target':vtarget,'opencv_current':cvcurrent,'opencv_target':cvtarget,
                 'vlm_minus_opencv_current':error(vcurrent,cvcurrent) if analysis else None,
                 'vlm_minus_opencv_target':error(vtarget,cvtarget) if analysis else None,
                 'vlm_error':ve,'opencv_error':ce,'vlm_criteria':criteria(ve,vtarget) if analysis else None,
                 'opencv_criteria':criteria(ce,cvtarget),'opencv_seconds':measurement_seconds,
                 'score':s['score'],'pose':s['pose'],'image':s['image'],
                 'action':state['actions'][event['iteration']-1]['action'] if event['iteration'] else None}
            rows.append(row)
            observations.append({'iteration':row['iteration'],'signed_error':ce,'relative_size_error':abs(ce[2])/cvtarget[2],
                                 'score':s['score'],'image':{'path':str(Path(s['image']['path']).relative_to(ROOT)),
                                  'capture_id':s['capture_id']},'best_capture_id':event['best_capture_id']})
        summary={'stop_reason':state['stop_reason'],'actions':state['iterations'],'restoration':state.get('restoration'),
                 'observations':len(observations),'engineering_complete':all(e.get('reason')=='API_BUDGET_EXHAUSTED' for e in state['errors'])
                    and len(measurements)==state['iterations']+1 and bool(state.get('restoration',{}).get('ok')),
                 'final':rows[-1] if observations else None}
        summary['timing']=timings(events)
        if not summary['engineering_complete']:
            summary['last_valid_observation']=summary['final'];summary['final']=None
        if observations and summary['engineering_complete']:
            summary['vlm_stop_matches_opencv_v32']=rows[-1]['opencv_criteria']['v32'] if state['stop_reason']=='BASIC_COMPOSITION_SATISFIED' else None
        reference=prior.get('evaluation',{}).get(task)
        if reference:
            reference_events=[json.loads(s) for s in (ROOT/'test-results/loop-cd-20261203'/task/'events.jsonl').read_text().splitlines()]
            summary['opencv_driven_reference']={'actions':len(reference['actions']),
                'final_errors':reference['rows'][-1]['errors'],'final_score':reference['rows'][-1]['score'],
                'timing':timings(reference_events)}
        record.setdefault('evaluation',{})[task]=summary
        if observations:
            sheets['tasks'][task]={'observations':observations,'current_criteria_evaluable':summary['engineering_complete'],
                'replay':{'target_image':{'path':str(Path(state['target_image']['path']).relative_to(ROOT))}}}
    record['independent_evaluation_notice']='OpenCV computed after tasks; never in Prompt, control, stopping or error correction.'
    record['actual_counts']={**counts,'api_requests':sum(record.get('budget',{}).get('api_requests',{}).values()),
                            'autonomous_actions':sum(record.get('budget',{}).get('actions',{}).values())}
    record['api_statistics']={'responses_received':responses,'response_seconds':round(api_seconds,3),'usage':tokens}
    (root/'measurement-comparison.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    with (root/'measurement-comparison.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f);writer.writerow(['task','iteration','kind','cx','cy','ch'])
        for row in rows:
            for kind in ('vlm_current','vlm_target','opencv_current','opencv_target','vlm_error','opencv_error'):
                writer.writerow([row['task'],row['iteration'],kind,*(row[kind] or [None,None,None])])
    if sheets['tasks']:
        export=runpy.run_path(str(ROOT/'scripts/export-camera-response.py'))
        export['write_comparisons'](root,sheets)
    path.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def run(root,retry_dc_from=None):
    root=Path(root).resolve();root.mkdir(parents=True,exist_ok=True);path=root/'experiment.json'
    if path.exists():raise RuntimeError('Existing experiment cannot be replayed; inspect it first')
    if not os.environ.get('DASHSCOPE_API_KEY'):raise RuntimeError('Set DASHSCOPE_API_KEY in this terminal; no key files are read')
    config=json.loads((ROOT/'configs/rehearsal.json').read_text(encoding='utf-8'))
    cd=json.loads((ROOT/'test-results/loop-cd-20261203/experiment.json').read_text(encoding='utf-8'))
    old=json.loads((ROOT/'test-results/loop-20261203/experiment.json').read_text(encoding='utf-8'))
    targets={
        'A':(ROOT/'test-results/loop-cd-20261203/C/result.json'),
        'D':Path(cd['D_target_candidates'][0]['capture']['frame']),
        'C':Path(old['target_C']['capture']['frame'])}
    initial=json.loads(targets['A'].read_text(encoding='utf-8'))['actions'][0]['before']['image']
    targets['A']=Path(initial['source_path'])
    expected={'A':initial['sha256'],'D':cd['D_target_candidates'][0]['capture']['transfer']['sha256'],
              'C':old['target_C']['capture']['transfer']['sha256']}
    for task,file in targets.items():
        if hashlib.sha256(file.read_bytes()).hexdigest()!=expected[task]:raise RuntimeError('Existing target changed: '+task)
    if hashlib.sha256((ROOT/'lmh/agent_tools.py').read_bytes()).hexdigest()!='6af1905ea82b92b7d662c4e4e8cc09a05b7aa50d622d8861fd3970a972f34c83':
        raise RuntimeError('Require frozen LMH v3.2')
    record={'stage':'5.5B','status':'RUNNING','tasks':{},'limits':{'api_requests':10,'autonomous_actions':7,'renders':10},
            'source_sha256':{str(f):hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in
                ['hk_agent/core.py','hk_agent/adapters.py','hk_agent/live.py','hk_agent/__main__.py','lmh/agent_tools.py','scripts/verify-vlm-loop.py']},
            'target_sha256':expected,'budget':{},'automatic_retries':0}
    tasks=('A','D','C')
    if retry_dc_from:
        prior_path=Path(retry_dc_from).resolve()/'experiment.json'
        prior=json.loads(prior_path.read_text(encoding='utf-8'))
        previous,task_limits,passed=retry_plan(prior)
        if prior['target_sha256']!=expected:raise RuntimeError('Retry targets differ from prior run')
        record.update(previous_spend=previous,task_limits=task_limits,passed_A=passed,
                      previous_experiment=str(prior_path),previous_experiment_sha256=hashlib.sha256(prior_path.read_bytes()).hexdigest())
        record['limits']['renders']=min(10,7-previous['actions']+2)
        tasks=('D','C')
    def save():
        text=json.dumps(record,ensure_ascii=False,indent=2)
        key=os.environ.get('DASHSCOPE_API_KEY')
        if key:text=text.replace(key,'[REDACTED]')
        temporary=path.with_suffix('.json.part');temporary.write_text(text,encoding='utf-8');temporary.replace(path)
    save()
    try:
        for task in tasks:
            if retry_dc_from and task=='C':
                api_left=10-record['previous_spend']['api_requests']-sum(record['budget'].get('api_requests',{}).values())
                action_left=7-record['previous_spend']['actions']-sum(record['budget'].get('actions',{}).values())
                if api_left<1:
                    record['status']='C_NOT_STARTED_STAGE_API_BUDGET_EXHAUSTED';break
                api_cap=min(4,api_left);action_cap=min(3,action_left,api_cap-1)
                record['task_limits']['C']=[api_cap,action_cap]
            api_cap,action_cap=record.get('task_limits',{}).get(task,LiveVLMBudget.LIMITS[task])
            selected=deepcopy(config);selected['target_image']=str(targets[task]);selected['limits']['max_iterations']=action_cap
            cfg=root/(task+'-config.json');cfg.write_text(json.dumps(selected,ensure_ascii=False,indent=2),encoding='utf-8')
            guard=LiveVLMBudget(record,save,task)
            print(f'===== {task}: real VLM + real camera; API<={api_cap}, motions<={action_cap} =====',flush=True)
            rc=agent_main(['--mode','live','--allow-api','--allow-remote','--allow-live-vlm','--allow-multiround',
                           '--api-budget',str(api_cap),'--live-action-cap',str(action_cap),'--config',str(cfg),
                           '--restore-baseline','--output',str(root/task)],execution_budget=guard,request_guard=guard)
            state=json.loads((root/task/'result.json').read_text(encoding='utf-8'))
            record['tasks'][task]={'run_id':state['run_id'],'stop_reason':state['stop_reason'],'actions':state['iterations'],
                                  'api_requests':state['api_requests_used'],'restoration':state.get('restoration')};save()
            if not can_continue(task,state,rc):
                raise RuntimeError('Task '+task+' did not pass the safety/order gate; no subsequent task')
        if all(task in record['tasks'] for task in tasks):record['status']='ALL_TASKS_EXECUTED'
    except BaseException as error:
        record['status']='STOPPED_NO_RETRY';record['error']=str(error);raise
    finally:
        save()
        try:evaluate(root)
        except Exception as error:
            record['post_evaluation_error']=type(error).__name__+': '+str(error);save()
        print('Experiment record:',path,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root',type=Path,default=ROOT/'test-results/vlm-live-20261208')
    parser.add_argument('--allow-api',action='store_true');parser.add_argument('--allow-remote',action='store_true')
    parser.add_argument('--evaluate-only',action='store_true')
    parser.add_argument('--retry-dc-from',type=Path,help='Reuse safe A pass and carry original stage API/action spend')
    args=parser.parse_args()
    if args.evaluate_only:evaluate(args.output_root)
    elif args.allow_api and args.allow_remote:run(args.output_root,args.retry_dc_from)
    else:parser.error('Execution requires --allow-api --allow-remote; evaluation only uses --evaluate-only')
