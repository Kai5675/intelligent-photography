"""Local, single-process experiment CLI. Inputs are staged separately from evaluation."""
import argparse, json, math, os, shutil, sys, time, urllib.request
from pathlib import Path
from PIL import Image

DEV = Path(__file__).resolve().parents[1]
PROJECT = Path(os.environ.get('HK_LOCAL_PROJECT', DEV)).resolve()
STAGE = PROJECT/'test-results/waterspeed-20261214/stage2'
STILL = PROJECT/'test-results/still-life-20261216'
ROOT = DEV/'test-results/semantic-lite'
sys.path.insert(0, str(DEV))
from hk_agent.semantic import SemanticModel, SemanticAgent, Task
from hk_agent.adapters import ImageStore, PairAnalyzer, load_scene
from hk_agent.core import Config, Agent
from hk_agent import local_backend as backend
from hk_agent.local_backend import LocalCamera as Camera, RecordingTools, blender, digest, read
from hk_agent.local_audit import (Audit, Budget, HTTPGate, NoRedirect, offline_network_guard,
                                  RecordedCommercialModel, model_environment)


def prepare():
    """Setup only. Each control directory gets one start pose, no goal extrinsics."""
    for case in ('ab','ba','vase'):
        base = (STILL if case=='vase' else STAGE)/'inputs/control'
        task = read(base/'task.json')
        scene = task['safety']
        target = base/'target.png'
        task.update(case_id=case, base=str(base), size=[512,512])
        if case != 'vase':
            if case == 'ba':
                start = read(STAGE/'inputs/evaluation/camera_poses.json')['B_front_left']
                m = start['camera_world']
                pose = dict(location=[row[3] for row in m[:3]],
                    rotation=[math.atan2(m[2][1],m[2][2]), -math.asin(m[2][0]), math.atan2(m[1][0],m[0][0])])
                task['initial_camera'] = dict(pose=pose,matrix_world=m,lens_mm=start['lens_mm'])
                scene['start_pose'] = pose
                target = STAGE/'live/images/T1-capture-01.png'
            task.update(visual_subject='the entire blue convertible car',size=[480,270])
            scene.update(orbit=dict(anchor_id='Orbit look-at',max_degrees=120),
                         subject_orientation='主体正面朝世界+X，主体自身左侧朝+Y')
        assert task['initial_camera']['pose'] == scene['start_pose']
        assert digest(base/'scene.blend') == task['scene_sha256']
        task['target_sha256'] = digest(target)
        d = ROOT/'cases'/case/'inputs/control'
        ctx = d/'context'
        cfg = ctx/'scenes'/scene['scene']/'scene.json'
        cfg.parent.mkdir(parents=True,exist_ok=False)
        (ctx/'data').mkdir()
        (ctx/'data/manifest.csv').write_text('case_id,scene,scene_version,scene_config,availability\n'
            +f"{case},{scene['scene']},{scene['version']},../scenes/{scene['scene']}/scene.json,available\n",encoding='utf8')
        cfg.write_text(json.dumps(scene,indent=2),encoding='utf8')
        (d/'task.json').write_text(json.dumps(task,indent=2),encoding='utf8')
        shutil.copyfile(target,d/'target.png')
        print(case,task['size'],len(scene['obstacles']),task['target_sha256'])


class RecordedSemantic(RecordedCommercialModel, SemanticModel):
    """Reuse the existing transport audit around SemanticModel.compare."""


class Fixture:
    """Two opposite motions through the actual policy and LMH, no API."""
    def __init__(self):
        self.images = []

    def compare(self, current, target, subject):
        i = len(self.images)
        self.images.append(digest(Path(current)))
        frame = dict(subject=subject, center=[.5,.5], height_ratio=.5, fully_visible=True,
                    view_angle='test', camera_height='test', features='fixture')
        return dict(current=frame,target=frame,view_match='matched' if i==2 else 'mismatched',
                    features_match=i==2,evidence='fixture',confidence='high',effect='fixture',
                    orbit=dict(direction=['ccw','cw','none'][i],degrees=30 if i<2 else 0),
                    progress='initial' if not i else 'improved',unsupported_requirements=[])


def local_mode(strategy, case, requested):
    """Only offer tasks supported by the prepared reference pair."""
    preferred = 'keep_view' if case=='vase' else 'match_view'
    if strategy=='basic':
        preferred = 'composition_only'
    if requested and requested not in ('composition_only',preferred):
        raise SystemExit(f'Unsupported task for {strategy}/{case}: {requested}')
    return requested or preferred


def daily_inputs(case):
    if case not in ('ab', 'ba', 'vase'):
        raise SystemExit('Unknown case')
    ctx = DEV/'configs/local'
    task = read(ctx/'tasks.json')[case]
    scene = load_scene(case,{case:ctx/(case+'.json')},ctx/'data/manifest.csv')
    if task['scene_id'] != scene['scene'] or not task['visual_subject'].strip():
        raise SystemExit('Missing or inconsistent scene/subject binding')
    if (set(task['subject_binding']) not in ({'collection'}, {'object'}) or
            not all(task['subject_binding'].values()) or not task['allowed_actions'] or
            set(task['allowed_actions']) - {'pan','tilt','dolly','orbit'}):
        raise SystemExit('Invalid subject binding or action permissions')
    if ('orbit' in task['allowed_actions']) != bool(scene.get('orbit')):
        raise SystemExit('Orbit requires both scene authorization and task permission')
    task['safety'] = scene
    assets = Path(os.environ.get('HK_PHOTO_ASSETS', DEV/'assets/local')).resolve()
    base = assets/task['scene_id']
    d = assets/case
    target = d/'target.png'
    if not target.exists():
        # Only accept the pinned, metadata-free RGB copy of this exact reference.
        target = DEV/'history/images'/(task['target_sha256'][:20]+'.png')
        task['target_sha256'] = task['display_sha256']
    for file in (base/'scene.blend', target):
        if not file.is_file():
            raise SystemExit(f'Missing {file}. See docs/semantic-lite.md')
    # The release copies differ only in sanitized embedded filesystem paths.
    if task.get('release_scene_sha256') == digest(base/'scene.blend'):
        task['scene_sha256'] = task['release_scene_sha256']
    task['base'] = str(base)
    verify_inputs(task, scene, case, base, target)
    return task, scene, target, ctx


def verify_inputs(task, scene, case, base, target):
    if (scene != task['safety'] or task['case_id']!=case or
            scene['start_pose'] != task['initial_camera']['pose'] or
            digest(base/'scene.blend')!=task['scene_sha256'] or
            digest(target)!=task['target_sha256']):
        raise SystemExit('Scene, start pose or target integrity check failed')


def run(args, *, job=None, uploaded=None, bridge=None):
    live = args.live or args.local
    if live and not os.environ.get('DASHSCOPE_API_KEY'):
        raise SystemExit('Missing model environment')
    case = args.case
    if args.inspect or args.local:
        args.mode = local_mode(args.strategy, case, args.mode)
    daily = args.inspect or args.local
    if daily:
        task, scene, target, ctx = daily_inputs(case)
    else:
        work = ROOT/'cases'/case
        d = work/'inputs/control'
        if not (d/'task.json').is_file():
            raise SystemExit('Missing prepared case. See docs/semantic-lite.md (--prepare).')
        task = read(d/'task.json')
        ctx = d/'context'
        target = d/'target.png'
        scene = load_scene(case,{case:ctx/'scenes'/task['safety']['scene']/'scene.json'},ctx/'data/manifest.csv')
        task['allowed_actions'] = ['pan','tilt','dolly'] + (['orbit'] if scene.get('orbit') else [])
        base = (STILL if case=='vase' else STAGE)/'inputs/control'
        task['base'] = str(base)
        verify_inputs(task, scene, case, base, target)
    semantic = args.strategy=='semantic-lite'
    cap = (6 if semantic else 5) if live or args.inspect else 3
    if args.inspect:
        with Image.open(target) as image:
            if image.size!=tuple(task['size']):
                raise SystemExit('Unexpected reference size')
            image.verify()
        if args.mode=='match_view' and not scene.get('orbit'):
            raise SystemExit('No trusted orbit configuration')
        print(f"LOCAL_READY {case} {args.strategy} {args.mode} | {task['visual_subject']} | "
              f"API <= {cap}, actions <= {cap-1}, renders <= {cap}")
        return
    # Historical slots remain exclusive. Daily runs get their own non-overwriting directory.
    if args.local:
        out = job.output if job else DEV/'runs/local'/f"{time.strftime('%Y%m%d-%H%M%S')}-{case}-{args.strategy}-{time.time_ns()}"
    else:
        out = ROOT/('take'+str(args.slot) if live else 'tool-check')
    audit = Audit(out)
    if uploaded is not None:
        if job is None:
            raise ValueError('Web upload requires a local job')
        target = out/'uploaded.png'
        target.write_bytes(uploaded)
        task['target_sha256'] = digest(target)
    print(out,flush=True)
    b = Budget(logical=cap if live else 0,sends=cap if live else 0,actions=cap-1,renders=cap)
    if job:
        job.meter = b
    camera = Camera(audit,b,task)
    tools = RecordingTools(audit,b)
    assert Path(tools.identity['path'])==DEV/'lmh/agent_tools.py'
    executor = backend.BasicExecutor(tools,camera,task,ctx)
    mode = args.mode or ('keep_view' if case=='vase' else 'match_view')
    instruction = {'keep_view':'保持观察面，仅匹配主体位置与大小。',
        'composition_only':'只调整主体位置与大小。',
        'match_view':'匹配目标水平观察面、主体位置和大小。'}[mode]
    instruction += f"固定{task['initial_camera']['lens_mm']}mm，无需复现精确高度。"
    photo = Task(instruction,mode)
    audit.save('experiment_manifest.json',dict(strategy=args.strategy,case=case,live=live,
        scene=task['scene_sha256'],target=task['target_sha256'],tool=tools.identity,
        target_source='upload' if uploaded is not None else 'preset',
        subject=task['visual_subject'],instruction=instruction if semantic else None,
        sources={f:digest(DEV/f) for f in ['hk_agent/adapters.py','hk_agent/core.py','hk_agent/semantic.py',
        'hk_agent/local_backend.py','hk_agent/local_audit.py','scripts/semantic_lite.py','scripts/semantic_worker.py']},budget=b.snapshot()))
    started = time.monotonic()
    with model_environment(live,'qwen4-max'):
        if live:
            gate = HTTPGate(audit,b,live=True,delegate=urllib.request.build_opener(NoRedirect()).open)
            client = (RecordedSemantic if semantic else RecordedCommercialModel)(
                audit,gate,budget=cap,permit_api=True,max_tokens=4096 if semantic else 1536,request_guard=b,
                audit=lambda event,**fields:audit.event('commercial_'+event,**fields))
        else:
            client = Fixture()
        agent_class = SemanticAgent if semantic else Agent
        extras = {'task':photo} if semantic else {}
        if job:
            agent_class = bridge[semantic]
            extras.update(job=job, delay=0)
        agent = agent_class(tools=tools,analyzer=PairAnalyzer(client),
            executor=executor,images=ImageStore(out/'frames'),scene=scene,case_id=case,
            subject=task['visual_subject'],target=target,output=out/'native',
            config=Config(max_iterations=cap-1,route=args.strategy),**extras)
        if job:
            audit.listener = agent.on_local_event
        if live:
            result = agent.run()
        else:
            with offline_network_guard():
                result = agent.run()
        audit.save('captures.json',camera.capture_rows)
        audit.save('run_result.json',dict(reason=result['stop_reason'],budget=b.snapshot(),
            elapsed=time.monotonic()-started,errors=result['errors'],successful_renders=camera.successful_renders))
        print(result['stop_reason'],b.used,flush=True)
        if job:
            agent.state['elapsed_seconds'] = time.monotonic()-started
            agent.persist()
            return agent.state
        if not live:
            assert result['stop_reason']=='SEMANTIC_TASK_SATISFIED'
            assert client.images==[r['sha256'] for r in camera.capture_rows] and client.images[0]!=client.images[1]
            assert backend.same_pose(camera.read_pose(),scene['start_pose'])


if __name__=='__main__':
    cli = argparse.ArgumentParser()
    command = cli.add_mutually_exclusive_group(required=True)
    for flag in ('prepare','check','live','evaluate','inspect','local'):
        command.add_argument('--'+flag,action='store_true')
    cli.add_argument('--strategy',choices=['basic','semantic-lite'],default='semantic-lite')
    cli.add_argument('--mode',choices=['match_view','composition_only','keep_view'])
    cli.add_argument('--case',choices=['ab','ba','vase'],default='ab')
    cli.add_argument('--slot',type=int,choices=range(1,5))
    args = cli.parse_args()
    if (args.inspect or args.local) and args.slot:
        cli.error('Daily photography does not use experiment slots')
    if args.prepare:
        prepare()
    elif args.evaluate:
        out = ROOT/('take'+str(args.slot) if args.slot else 'tool-check')
        case = read(out/'experiment_manifest.json')['case']
        base = (STILL if case=='vase' else STAGE)/'inputs/control'
        if blender(base,'evaluate',out,out/'evaluation.log'):
            raise SystemExit('Evaluation failed. See evaluation.log')
    elif args.live and not args.slot:
        cli.error('Choose an unused --slot 1..4')
    elif args.check and (args.case!='ab' or args.strategy!='semantic-lite' or args.mode):
        cli.error('Use --check with defaults')
    else:
        run(args)
