"""Build the public offline view from local evidence. No provider or Blender imports."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from PIL import Image

DEV = Path(__file__).resolve().parents[1]


sys.path.insert(0, str(DEV))
from hk_agent.photo_display import actions_list, describe, outcome


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def events(path, name):
    return [json.loads(s) for s in (path / (name+'.jsonl')).read_text(encoding='utf8').splitlines()]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def photo(source, digest, out):
    require(hashlib.sha256(source.read_bytes()).hexdigest() == digest, 'Capture hash mismatch')
    # Keep exact RGB values and drop embedded Blender file/scene metadata.
    image = Image.open(source).convert('RGB')
    key = 'images/'+digest[:20]+'.png'
    image.info.clear()
    image.save(out/key)
    with Image.open(out/key) as saved:
        require(saved.tobytes()==image.tobytes(), 'RGB mismatch')
    return key


def motion(action):
    if not action:
        return ''
    name = action.get('name') or action['operation']
    amount = action['value'] if 'value' in action else action['amount']
    return f'{name} {amount:+g}'+('°' if name in ('orbit','pan','tilt') else ' u')


def export(path, key, strategy, scene, target, summary, out):
    sem = strategy=='Semantic-Lite'
    coach = strategy=='Coach'
    vase = scene=='白陶静物'
    result = read(path/'run_result.json')
    captures = read(path/'captures.json')
    rows = read(path/('comparison.json' if sem or vase else 'trajectory.json'))['rows']
    model = events(path,'model_requests')
    trace = events(path,'decision_trace')
    asks = [x['actual_images'] for x in model if x['event']=='request']
    tokens = [x['usage']['total_tokens'] for x in model if x['event']=='response']
    budget = (result.get('budget') or result['budgets'])['used']
    require(len(tokens)==len(asks)==budget['actual_network_sends'], 'Incomplete API record')
    require(len(rows)==len(captures)==budget['renders']==budget['actions']+1, 'Incomplete trajectory')
    target_hash = asks[0][1]['sha256']
    ref = photo(target,target_hash,out)
    steps = [x['action'] for x in trace if x['event']=='basic_step_requested']
    analyses = [x['analysis'] for x in trace if x['event']=='basic_analysis']
    if coach:
        guide = next(x for x in trace if x['event']=='coach_guide')
        checks = [x for x in trace if x['event']=='coach_verification']
        correction = next(x['action_text'] for x in trace if x['event']=='coach_correction')
        steps = [x['action'] for x in rows[1:]]
    if sem:
        steps = [x['executed'] for x in rows[1:]]
    frames = []
    for i,(row,cap) in enumerate(zip(rows,captures)):
        digest = cap['sha256']
        require(digest==row['sha256'], 'Evaluation frame mismatch')
        expected = [target_hash,captures[0]['sha256'],digest] if coach and i else [digest,target_hash]
        require([x['sha256'] for x in asks[i]]==expected, 'Model frame mismatch')
        if coach and i==len(rows)-1:
            require([x['sha256'] for x in asks[-1]]==expected, 'Correction mismatch')
        img = photo(Path(cap['image']),digest,out)
        actions = actions_list(steps[i-1]) if i else []
        incoming = ' → '.join(motion(a) for a in actions) or '初始机位'
        next_step = ' → '.join(motion(a) for a in actions_list(steps[i])) if i<len(steps) else ''
        if coach:
            status = ('步骤通过' if checks[i-1]['is_achieved'] else '步骤未通过') if i else '初始规划'
            vision = checks[i-1]['feedback'] if i else guide['analysis']
            why = ('原规划 · '+guide['steps'][i]['rationale']+' 验收条件 · '+guide['steps'][i]['success_check']
                   if next_step else '修正建议「'+correction+'」因预算耗尽未执行。')
        else:
            obs = row['decision']['observation'] if sem else analyses[i]
            a,b = obs['current'],obs['target']
            vision = a['view_angle']+' → '+b['view_angle']+'。'
            if sem:
                status = {'matched':'观察面匹配','mismatched':'观察面不同','uncertain':'观察面不确定'}[obs['view_match']]
                vision += obs['evidence']
                if i:
                    vision += ' '+obs['effect']
            else:
                status = '未做语义验收'
                vision += '模型估计的中心与高度占比为 '+str(a['center'])+'、'+str(a['height_ratio'])+'，目标为 '+str(b['center'])+'、'+str(b['height_ratio'])+'。'
            why = ('观察面与二维构图均达标。' if sem else '中心及高度占比进入容差。')
            if next_step:
                why = actions_list(steps[i])[0].get('why') or '依据本轮观察面差异采用模型环绕建议，路径校验通过。'
        err = row.get('errors') or [row['absolute_composition_error'][k] for k in ('x','y','height_ratio')]
        frames.append(dict(image=img,action=incoming,actions=[{k:v for k,v in a.items() if k in ('name','value','operation','amount','unit')} for a in actions],
                           guidance=[describe(a) for a in actions],camera={k:cap['camera'][k] for k in ('pose','lens_mm')},next=next_step,why=why,vision=vision,
                           view=status,error=err,pose=row.get('pose_error'),
                           passed=row.get('composition_pass',row.get('pass_2d')),
                           score=row.get('pixel_score',row.get('score'))))
    stop = result.get('reason') or result['status']
    return dict(id=key,strategy=strategy,scene=scene,target=ref,summary=summary,frames=frames,
                outcome=outcome(stop, bool(steps)),stop=stop,api=len(asks),tokens=sum(tokens),actions=budget['actions'],
                renders=budget['renders'],seconds=result.get('elapsed') or result['elapsed_seconds'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('archive',type=Path,help='Original project root containing the local test-results')
    parser.add_argument('--output',type=Path,default=DEV/'history')
    args = parser.parse_args()
    root = args.archive/'test-results'
    w = root/'waterspeed-20261214/stage2/live'
    v = root/'still-life-20261216'
    r = DEV/'test-results/semantic-lite'
    ab = 'Waterspeed A → B'
    b = w/'images/target.png'
    vase = v/'inputs/control/target.png'
    cases = [
        (r/'take1','semantic-ab','Semantic-Lite',ab,b,'车尾切换到车头。观察面和构图均通过，世界高度与半径仍有偏差。'),
        (r/'take2','semantic-ba','Semantic-Lite','Waterspeed B → A',w/'images/T1-capture-01.png','反向环绕到车尾。车身宽度占比仍差7.08个百分点，宽度未纳入验收。'),
        (r/'take3','semantic-vase','Semantic-Lite','白陶静物',vase,'保持观察面，先居中再推近。对称瓶身无法验证唯一的环绕方位。'),
        (w/'T1-A-to-B-subject-fixed','basic-ab','Basic',ab,b,'修正视觉主体后的补充实验。模型区分了车尾和车头，但控制器只校正二维构图。'),
        (w/'T2-A-to-B','coach-ab','Coach',ab,b,'第一步已切换至车头。随后按原计划下降，垂直中心偏差扩大至12.43个百分点。修正未执行。'),
        (v/'runs/take1','basic-vase','Basic','白陶静物',vase,'两次摇镜与两次推进后构图达标。历史记录未计算三维机位误差。')]
    out = args.output
    (out/'images').mkdir(parents=True,exist_ok=True)
    data = [export(*case,out) for case in cases]
    text = json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)
    require(not re.search(r'(?i)[a-z]:\\\\|https?://|sk-[a-z0-9]{12}|bearer |api_key|password|data:image',text),'Private data marker')
    (out/'records.js').write_text('const records = '+text+';\n',encoding='utf8')
    for entry in data:
        print(entry['id'],entry['tokens'],entry['stop'],entry['frames'][-1]['score'])


if __name__=='__main__':
    main()
