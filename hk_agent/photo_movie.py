"""Independent, on-demand reconstructions for verified local camera receipts."""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading
import uuid

from .adapters import ROOT, LMHTools
from .core import same_pose, AgentFault
from .demo_live import CameraLease
from .local_backend import read
from .photo_display import actions_list

HISTORY = ROOT/'history'
CACHE = ROOT/'runs/videos'
BUNDLED = HISTORY/'media/Waterspeed-AB-orbit.mp4'
_lock = threading.Lock()
_jobs = {}


def history_record(key):
    records = json.loads((HISTORY/'records.js').read_text(encoding='utf8').split('=', 1)[1].strip().removesuffix(';'))
    return next(r for r in records if r['id'] == key)


def history_plan(record):
    case = {'Waterspeed A → B':'ab', 'Waterspeed B → A':'ba', '白陶静物':'vase'}[record['scene']]
    if record['strategy'] == 'Coach':
        raise ValueError('Coach使用独立动作工具，尚未校验其连续插值。')
    fs = record['frames']
    return make_plan(case, [f['camera'] for f in fs], [f['actions'] for f in fs[1:]])


def live_plan(directory):
    s = read(directory/'native/result.json')
    caps = read(directory/'captures.json')
    rows = s['actions']
    if (s['status'] != 'STOPPED' or not (s.get('current') or {}).get('valid')
            or len(rows)+1 != len(caps) or not rows):
        raise ValueError('缺少完整的执行回图或最终机位。')
    for i, row in enumerate(rows):
        for field, cap in [('before',caps[i]), ('after',caps[i+1])]:
            snap = row.get(field) or {}
            if (not row['validation']['ok'] or not snap.get('valid') or
                    snap['image']['sha256'] != cap['sha256'] or not same_pose(snap['pose'], cap['camera']['pose'])):
                raise ValueError('动作与回图不对应。')
    return make_plan(s['case_id'], [c['camera'] for c in caps], [actions_list(r['action']) for r in rows])


def make_plan(case, cameras, groups):
    from scripts.semantic_lite import daily_inputs
    task, scene, _, _ = daily_inputs(case)
    if not groups or len(groups)+1 != len(cameras) or not all(groups) or not same_pose(cameras[0]['pose'], task['initial_camera']['pose']):
        raise ValueError('缺少匹配的起始机位或运动。')
    tools = LMHTools().ns
    apply = tools['apply_action']
    segments = []
    for before, actions, after in zip(cameras, groups, cameras[1:]):
        if before['lens_mm'] != after['lens_mm'] or before['lens_mm'] != task['initial_camera']['lens_mm']:
            raise ValueError('焦距发生变化。')
        pose = before['pose']
        for a in actions:
            if a['name'] not in task['allowed_actions']:
                raise ValueError('没有该动作的轨迹重建支持。')
            loc, rot = apply(pose, a, scene)
            if a['name'] == 'orbit':
                # Original rigid orbit interpolation requires the camera to already face the pivot.
                _, expected = apply(pose, dict(name='pan', value=a['value'], unit='degree'))
                if not same_pose(dict(location=loc, rotation=expected), dict(location=loc, rotation=rot)):
                    raise ValueError('环绕起点朝向与现有连续重建方式不符。')
            end = dict(location=loc, rotation=rot)
            segments.append(dict(start=pose, end=end, action={k:a[k] for k in ('name','value','unit')}))
            pose = end
        if not same_pose(pose, after['pose']):
            raise ValueError('重建终点与回读位姿不一致。')
        segments[-1]['end'] = after['pose']
    return dict(segments=segments, size=task['size'], lens=cameras[0]['lens_mm'], anchor=scene.get('anchor'),
                scene=str(Path(task['base'])/'scene.blend'), sha256=task['scene_sha256'])


def key_for(plan):
    return hashlib.sha256(json.dumps({k:v for k,v in plan.items() if k!='scene'}, sort_keys=True).encode()).hexdigest()


@lru_cache(maxsize=1)
def bundled_motion():
    rec = history_record('semantic-ab')['frames']
    return rec[0]['camera'], rec[1]['actions'][0], rec[1]['camera']


def status(plan):
    if BUNDLED.is_file() and len(plan['segments']) == 1:
        start, action, end = bundled_motion()
        segment = plan['segments'][0]
        if (plan.get('lens') == start['lens_mm'] and segment['action']['name'] == action['name']
                and segment['action']['value'] == action['value']
                and same_pose(segment['start'],start['pose']) and same_pose(segment['end'],end['pose'])
                and Path(plan['scene']).parent.name == 'waterspeed'):
            return '已生成 · 真实动作轨迹的连续重建', BUNDLED
    key = key_for(plan)
    path = CACHE/key/'motion.mp4'
    if path.is_file() and path.stat().st_size:
        return '已生成 · 真实动作轨迹的连续重建', path
    return _jobs.get(key, '可以生成 · 使用本机Blender补渲染'), None


def available():
    exe = os.environ.get('HK_BLENDER_EXE')
    return bool(exe and Path(exe).is_file())


def generate(plan):
    key = key_for(plan)
    with _lock:
        note, path = status(plan)
        if path or note.startswith('生成中'):
            return note
        if not available():
            return '无法生成 · 未配置本地Blender'
        if any(v.startswith('生成中') for v in _jobs.values()):
            return '已有视频正在生成，请稍后再试。'
        try:
            lease = CameraLease(CACHE/'render.lock')
        except (OSError, AgentFault):
            return '无法启动 · 请检查写入权限或等待另一个视频完成。'
        if status(plan)[1]:
            lease.close()
            return '已生成'
        _jobs[key] = '生成中 · 可以继续查看照片'
        try:
            threading.Thread(target=_render, args=(key, plan, lease), daemon=False).start()
        except RuntimeError:
            lease.close()
            _jobs[key] = '生成失败 · 后台线程无法启动。'
        return _jobs[key]


def _render(key, plan, lease):
    d = CACHE/key
    try:
        attempt = d/uuid.uuid4().hex[:12]
        attempt.mkdir(parents=True)
        recipe = attempt/'trajectory.json'
        recipe.write_text(json.dumps(plan), encoding='utf8')
        env = {k:v for k,v in os.environ.items() if not k.startswith(('DASHSCOPE_', 'MCP_', 'COACH_VLM_'))}
        command = [env['HK_BLENDER_EXE'], '--background','--factory-startup','--disable-autoexec',
                   '--python-exit-code','1','--threads','6',plan['scene'],'--python',
                   str(ROOT/'scripts/photo_movie_worker.py'),'--',str(recipe)]
        with (attempt/'render.log').open('wb') as log:
            subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=env, timeout=3600, check=True)
        movie = attempt/'motion.mp4'
        if not movie.is_file() or not movie.stat().st_size:
            raise ValueError('Missing MP4')
        movie.replace(d/'motion.mp4')
        _jobs[key] = '已生成'
    except (OSError, ValueError, subprocess.SubprocessError):
        _jobs[key] = '生成失败 · 可重试，诊断记录已保存在 runs/videos。'
    finally:
        lease.close()
