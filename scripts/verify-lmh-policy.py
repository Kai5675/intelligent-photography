"""Offline G1..G4 evaluation on measured C/D/E/F states, not a new trajectory."""

import argparse
import hashlib
import json
from pathlib import Path
import runpy
import socket
import sys
import tempfile
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from hk_agent.adapters import LMHTools

GROUPS = {
    'G1':{'center_tol':.05,'size_tol_rel':0,'size_tol_abs':.05,'step_policy':{'mode':'fixed'}},
    'G2':{'center_tol':.05,'size_tol_rel':0,'size_tol_abs':.05,'step_policy':{'mode':'adaptive'}},
    'G3':{'center_tol':.02,'size_tol_rel':.08,'size_tol_abs':.01,'step_policy':{'mode':'fixed'}},
    'G4':{'center_tol':.02,'size_tol_rel':.08,'size_tol_abs':.01,'step_policy':{'mode':'adaptive'}}}


def goal(current,target,requirements):
    return {'target_center':target[:2] if 'center' in requirements else current[:2],
            'target_height_ratio':target[2] if 'height_ratio' in requirements else current[2]}


def motions(result):
    return [(a['name'],a['value'],a['unit']) for a in result['actions']]


def evaluate():
    tools=LMHTools()
    report={'scope':'Offline actions at measured historical states; not v3.3 convergence evidence',
            'api_calls':0,'ssh_connections':0,'new_renders':0,'source':tools.identity,'groups':GROUPS,
            'samples':[],'final_historical_states':{},'source_data_sha256':{}}
    archive=ROOT/'lmh/docs/deliveries/v3.2-20261202/runtime.zip'
    with tempfile.TemporaryDirectory() as temp,zipfile.ZipFile(archive) as saved:
        path=Path(temp)/'agent_tools.py';path.write_bytes(saved.read('agent_tools.py'))
        old=runpy.run_path(str(path))['goal_to_actions']
        for name in ('loop-cd-20261203','loop-ef-prompts3-20261203'):
            data_path=ROOT/'test-results'/name/'camera-response.json'
            data=json.loads(data_path.read_text(encoding='utf-8'))
            report['source_data_sha256'][str(data_path.relative_to(ROOT))]=hashlib.sha256(data_path.read_bytes()).hexdigest()
            for row in data['actions']:
                current,target=row['before'],row['target']
                task=data['tasks'][row['task']]
                needs=task['replay']['agent_limits']['requirements']
                request=goal(current,target,needs)
                results={group:tools.goal_to_actions(request,current[:2],current[2],max_actions=1,**settings)
                         for group,settings in GROUPS.items()}
                previous=old(request,current[:2],current[2],max_actions=1,explain=True)
                assert motions(previous)==motions(results['G1'])
                report['samples'].append({'task':row['task'],'iteration':row['iteration'],
                    'current':current,'target':target,'requirements':needs,'results':results,
                    'v3_2_fixed_compatibility':True})
            for task_name,task in data['tasks'].items():
                rows=[r for r in data['actions'] if r['task']==task_name]
                current,target=rows[-1]['after'],rows[-1]['target']
                needs=task['replay']['agent_limits']['requirements']
                report['final_historical_states'][task_name]={'current':current,'target':target,'requirements':needs,
                    'results':{group:tools.goal_to_actions(goal(current,target,needs),current[:2],current[2],max_actions=1,**settings)
                               for group,settings in GROUPS.items()}}
    report['sample_count']=len(report['samples'])
    report['e_g1_g2_same_actions']=all(motions(r['results']['G1'])==motions(r['results']['G2']) for r in report['samples'] if r['task']=='E')
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'test-results/lmh-v3.3-20261209/policy-comparison.json')
    args=parser.parse_args()
    with patch.object(socket,'socket',side_effect=AssertionError('Network forbidden')):
        report=evaluate()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'samples':report['sample_count'],'E_G1_G2_same':report['e_g1_g2_same_actions'],
                      'scope':report['scope']},ensure_ascii=False))


if __name__=='__main__':main()
