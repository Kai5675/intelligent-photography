"""Photography tests over the existing LMH HTTP chain; manual SCP downloads."""

import argparse
import hashlib
import json
import math
import runpy
import socket
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path, PureWindowsPath

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent


def same(a, b):
    return all(len(a[k]) == len(b[k]) == 3 and all(abs(x-y)<1e-5 for x,y in zip(a[k],b[k])) for k in ('location','rotation'))


def load_tools():
    return runpy.run_path(str(ROOT/'lmh'/'agent_tools.py'))['call_tool'].__globals__


def execute():
    run_id='lmh-photo-'+datetime.now().strftime('%Y%m%d')+'-'+uuid.uuid4().hex[:10]
    directory=ROOT/'test-results'/run_id
    directory.mkdir(parents=True,exist_ok=False)
    report=directory/'verification.json'
    result={'run_id':run_id,'remote_directory':'D:/Virtual_flat/hk/tests/'+run_id,'stages':{},'renders':[]}
    tools=load_tools()
    raw=tools['call_tool']
    tools['MCP_TIMEOUT']=120

    def save():
        report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')

    def call(name, arguments=None):
        if name!='render_image': return raw(name,arguments)
        args=dict(arguments or {})
        filename=f"frame-{len(result['renders'])+1:03d}.png"
        args.update(filename=filename,output_dir=result['remote_directory'])
        pose=tools['get_camera_pose']()
        start=time.monotonic()
        reply=raw(name,args)
        expected=result['remote_directory']+'/'+filename
        if PureWindowsPath(reply.get('path',''))!=PureWindowsPath(expected):
            raise RuntimeError('Unexpected renderer path; stop without retry')
        result['renders'].append({'remote_path':reply['path'],'filename':filename,'pose':pose,'render_call_seconds':round(time.monotonic()-start,4)})
        save()
        return reply

    tools['call_tool']=call
    try:
        scene=call('get_scene_info')
        if scene['active_camera']!='HK_Stage3_Camera' or scene['resolution']!=[512,512]:
            raise RuntimeError('Expected retained HK 512x512 test scene; do not rebuild automatically')
        result['scene']=scene
        baseline=tools['get_camera_pose']()
        result['baseline']=baseline
        case='hk_'+run_id
        raw('save_pose',{'name':case})
        actions=[]
        for rotated in (False,True):
            origin={k:list(v) for k,v in baseline.items()}
            if rotated: origin['rotation'][2]+=math.pi/2
            for name in (('truck','dolly') if rotated else ('truck','dolly','pedestal','pan','tilt')):
                unit='degree' if name in ('pan','tilt') else 'scene_unit'
                for sign in (1,-1):
                    action={'name':name,'value':sign*(5 if unit=='degree' else .25),'unit':unit}
                    assert tools['validate'](case,action)['ok']
                    tools['_set_pose'](origin)
                    loc,rot=tools['apply_action'](origin,action)
                    expected={'location':loc,'rotation':rot}
                    tools['_set_pose'](expected)
                    actual=tools['get_camera_pose']()
                    assert same(actual,expected)
                    actions.append({'rotated_90_degrees':rotated,'action':action,'before':origin,'after':actual})
        raw('restore_pose',{'name':case})
        assert same(tools['get_camera_pose'](),baseline)
        result['stages']['3.1']={'result':'PASS','actions':actions,'focal_control':'not exposed; no extension',
                                'coordinates':'see recorded before/after poses; semantics follow the loaded LMH revision',
                                'agent_tools_sha256':hashlib.sha256((ROOT/'lmh/agent_tools.py').read_bytes()).hexdigest()}
        save();print('3.1 PASS: 14 signed movement checks and restore',flush=True)

        result['result']='NUMERIC_PASS_AWAITING_RENDER'
        save();print('3.1 complete. Render is a separate command after GPU availability is confirmed.',flush=True)
    except Exception as e:
        result['result']='STOPPED';result['error']=f'{type(e).__name__}: {e}';save()
        raise
    finally:
        tools['call_tool']=raw
        print('Record: '+str(report),flush=True)



def render_phase(run_id, high_level=False):
    if not __import__('re').fullmatch(r'lmh-photo-\d{8}-[a-f0-9]{10}',run_id): raise ValueError('Invalid run ID')
    directory=ROOT/'test-results'/run_id
    report=directory/'verification.json'
    result=json.loads(report.read_text(encoding='utf-8'))
    if result.get('result')=='STOPPED': raise RuntimeError('Prior execution stopped; inspect actual state before any retry')
    tools=load_tools(); raw=tools['call_tool']; tools['MCP_TIMEOUT']=120
    baseline=result['baseline']; case='hk_'+run_id
    # The run may contain earlier evidence; new remote filenames must be unique.
    session=result.setdefault('render_session_id',uuid.uuid4().hex[:10])
    alternate={'location':[-8,-7,5], 'rotation':[1.2042,0,-.8042]}
    def save(): report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    def call(name, arguments=None):
        if name!='render_image': return raw(name,arguments)
        args=dict(arguments or {});filename=args.get("filename") or f"frame-{session}-{len(result['renders'])+1:03d}.png"
        if PureWindowsPath(filename).name!=filename or any(r["filename"]==filename for r in result["renders"]): raise RuntimeError("Unsafe or reused render filename")
        args.update(filename=filename,output_dir=result['remote_directory'])
        pose=tools['get_camera_pose']();started=time.monotonic();reply=raw(name,args)
        if PureWindowsPath(reply.get('path',''))!=PureWindowsPath(result['remote_directory']+'/'+filename): raise RuntimeError('Unexpected renderer path')
        after=tools['get_camera_pose']()
        if not same(pose,after): raise RuntimeError('Camera changed during render; image/pose pairing is invalid')
        result['renders'].append({'remote_path':reply['path'],'filename':filename,'pose':pose,'pose_after_render':after,'render_call_seconds':round(time.monotonic()-started,4)})
        save();return reply
    tools['call_tool']=call
    try:
        if high_level:
            if result['stages']['3.2']['result']!='PASS': raise RuntimeError('Download and validate stage 3.2 images first')
            if not same(tools['get_camera_pose'](),baseline): raise RuntimeError('Unexpected camera state before high-level tests')
            current_scene=raw('get_scene_info')
            if current_scene['active_camera']!='HK_Stage3_Camera': raise RuntimeError('Not the dedicated HK camera')
            # Give the unchanged LMH resolver an explicit HK-only fixture tree.
            # It still reads a real manifest and enforces its authoritative mapping.
            context=directory/'validation-context'
            if context.exists(): raise RuntimeError('Validation context already exists; inspect prior execution before retry')
            (context/'data').mkdir(parents=True)
            (context/'scenes/hk_color_geometry').mkdir(parents=True)
            scene_config={
                'scene':'hk_color_geometry','version':'stage53-v3','start_pose':baseline,
                'activity_bounds':{'x':[-15,15],'y':[-15,15],'z':[.1,15]},
                'max_step':{'degree':15,'scene_unit':2},'collision_proxy':True,
                'obstacles':[{'name':o['name']+'_conservative_proxy','center':o['location'],'half_size':[2,2,2]}
                             for o in current_scene['objects'] if o['type']=='MESH' and o['name']!='HK_Ground'],
                'constraint_scope':'HK test operating region; conservative 2-unit half-extents around observed primitive centers. Ground enforced by positive Z bound. Not measured mesh bounds or full collision acceptance.',
                'source_scene':current_scene,'baseline_source':'actual get_camera_pose from retained HK scene.blend',
                'per_image_pose':{r['filename']:r['pose'] for r in result['renders']},
            }
            (context/'scenes/hk_color_geometry/scene.json').write_text(json.dumps(scene_config,ensure_ascii=False,indent=2),encoding='utf-8')
            case='hk_color_geometry'
            import csv
            with (context/'data/manifest.csv').open('w',encoding='utf-8',newline='') as f:
                writer=csv.DictWriter(f,fieldnames=['case_id','scene','scene_config','availability'])
                writer.writeheader();writer.writerow({'case_id':case,'scene':case,'scene_config':'../scenes/hk_color_geometry/scene.json','availability':'available'})
            tools['HERE']=str(context);tools['MANIFEST_PATH']=str(context/'data/manifest.csv')
            native_run='hk-stage53-'+session
            resets=[]
            for _ in range(2):
                tools['_set_pose'](alternate)
                reply=tools['reset'](case,run_id=native_run,output_dir=result['remote_directory'])
                pose=tools['get_camera_pose']()
                assert reply['scene_loaded'] and reply['pose_source']=='scene' and same(pose,baseline)
                resets.append({'reply':reply,'pose':pose})
                result['stages'].setdefault('3.3',{}).update(result='RUNNING',reset=resets,agent_tools_sha256=hashlib.sha256((ROOT/'lmh/agent_tools.py').read_bytes()).hexdigest());save()
            before=tools['get_camera_pose']()
            action={'name':'pan','value':5,'unit':'degree'}
            validation=tools['validate'](case,action,current_pose=before)
            assert validation['ok']
            preview=tools['preview'](case,action,target=None,run_id=native_run,output_dir=result['remote_directory'])
            preview_after=tools['get_camera_pose']()
            loc,rot=tools['apply_action'](before,action)
            assert preview.get('frame') and preview.get('note') is None and same(preview['pose'],{'location':loc,'rotation':rot}) and same(preview_after,before)
            result['stages']['3.3'].update(preview=preview,preview_readback=preview_after,validation=validation);save()
            action={'name':'truck','value':.25,'unit':'scene_unit'}
            step_validation=tools['validate'](case,action,current_pose=tools['get_camera_pose']())
            assert step_validation['ok']
            loc,rot=tools['apply_action'](before,action)
            step=tools['step'](action,base_id=case,run_id=native_run,output_dir=result['remote_directory'])
            actual=tools['get_camera_pose']()
            assert same(step['pose'],{'location':loc,'rotation':rot}) and same(actual,step['pose'])
            result['stages']['3.3'].update(step=step,step_readback=actual,step_validation=step_validation);save()
            # State is confirmed. Restore the user's baseline once, without rendering.
            tools['reset'](case,render=False)
            assert same(tools['get_camera_pose'](),baseline)
            result['stages']['3.3'].update(result='EXECUTION_CHECKED_AWAITING_LOCAL_SCORE',baseline_restored=True,
                configuration=str(context),case_id=case,run_id=native_run,preview_target=None,
                collision_acceptance='Conservative test proxies only; no full mesh collision claim')
            result['result']='AWAITING_SCP';save()
            print('High-level reset/validate/preview/step executed, baseline restored. Download next:',flush=True)
            print(f"powershell.exe -NoProfile -ExecutionPolicy Bypass -File '{ROOT.as_posix()}/scripts/download-lmh-images.ps1' -RunId {run_id}",flush=True)
        else:
            if result.get('view_a'): raise RuntimeError('This run already rendered; preserve its outputs')
            if not same(tools['get_camera_pose'](),baseline): raise RuntimeError('Camera changed since numeric verification; stop for review')
            scene=raw('get_scene_info')
            if scene['render_engine'] not in ('CYCLES','BLENDER_EEVEE','BLENDER_EEVEE_NEXT') or scene['resolution']!=[512,512]: raise RuntimeError('Expected retained HK 512x512 render configuration')
            result['render_scene']=scene
            # A service restart loses only the in-memory pose store, not 3.1 evidence.
            raw('save_pose',{'name':case})
            result['view_a']=call('render_image',{})['path']
            # A different azimuth, keeping the existing camera height/lens.
            alternate={'location':[-8,-7,5], 'rotation':[1.2042,0,-.8042]}
            tools['_set_pose'](alternate)
            result['view_b']=call('render_image',{})['path']
            result['stages']['3.2']={'result':'RENDERED_AWAITING_SCP'}
            save();print('3.2: two real renders complete; SCP validation pending',flush=True)
            tools['_set_pose'](baseline)
            result['result']='AWAITING_SCP';save()
            print(f"powershell.exe -NoProfile -ExecutionPolicy Bypass -File '{ROOT.as_posix()}/scripts/download-lmh-images.ps1' -RunId {run_id}",flush=True)
    except Exception as e:
        result['result']='STOPPED';result['error']=f'{type(e).__name__}: {e}'
        try: result['pose_after_failure']=tools['get_camera_pose']()
        except Exception as read_error:
            result['pose_after_failure']=None;result['readback_error']=str(read_error)
        save();raise
    finally:
        tools['call_tool']=raw
        print('Record: '+str(report),flush=True)


def logic_phase(run_id):
    """Checks that remain useful even when no renderer is available."""
    if not __import__('re').fullmatch(r'lmh-photo-\d{8}-[a-f0-9]{10}',run_id): raise ValueError('Invalid run ID')
    report=ROOT/'test-results'/run_id/'verification.json'
    result=json.loads(report.read_text(encoding='utf-8'))
    tools=load_tools();tools['MCP_TIMEOUT']=15
    baseline=result['baseline'];case='hk_'+run_id
    if not same(tools['get_camera_pose'](),baseline): raise RuntimeError('Unexpected camera state; no write attempted')
    tools['call_tool']('save_pose',{'name':case})
    resets=[]
    for _ in range(2):
        alternate={k:list(v) for k,v in baseline.items()};alternate['location'][0]+=.1
        tools['_set_pose'](alternate)
        reply=tools['reset'](case,render=False)
        observed=tools['get_camera_pose']()
        assert reply['frame'] is None and same(observed,baseline)
        resets.append(observed)
    invalid={'name':'pan','value':30,'unit':'degree'}
    assert not tools['validate'](case,invalid)['ok']
    assert tools['preview'](case,invalid)['ok'] is False
    try: tools['step'](invalid,base_id=case)
    except tools['ToolError']: pass
    else: raise AssertionError('Invalid step accepted')
    assert same(tools['get_camera_pose'](),baseline)
    old_url=tools['MCP_URL']
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',0));closed_port=probe.getsockname()[1]
    try:
        tools['MCP_URL']=f'http://127.0.0.1:{closed_port}/mcp'
        try: tools['get_camera_pose']()
        except tools['ToolError'] as error: connection_error=str(error)
        else: raise AssertionError('Disconnected endpoint did not fail')
    finally: tools['MCP_URL']=old_url
    assert same(tools['get_camera_pose'](),baseline)
    old_images=ROOT/'test-results'/'camera-b4190914bef5'
    scores={'identical':tools['score'](str(old_images/'view-a.png'),str(old_images/'view-a.png')),
            'different':tools['score'](str(old_images/'view-a.png'),str(old_images/'view-b.png')),
            'source':'historical 9876 images; not new 9877 render acceptance'}
    assert scores['identical']==1.0 and scores['different']<1.0
    # An existing .blend file cannot be an output directory: LMH fails at
    # os.makedirs before calling Blender's renderer or touching image state.
    raw=tools['call_tool']
    def reject_before_render(name,args=None):
        if name=='render_image':
            return raw(name,{'output_dir':'D:/Virtual_flat/hk/tests/photo-20261124-24063744f9/scene.blend','filename':'must-not-exist.png'})
        return raw(name,args)
    tools['call_tool']=reject_before_render
    try:
        failed_preview=tools['preview'](case,{'name':'pan','value':5,'unit':'degree'})
        assert failed_preview.get('ok') is False and same(tools['get_camera_pose'](),baseline)
        action={'name':'truck','value':.25,'unit':'scene_unit'}
        try: tools['step'](action,base_id=case)
        except tools['ToolError'] as error: step_error=str(error)
        else: raise AssertionError('Expected failure before renderer invocation')
        observed=tools['get_camera_pose']()
        loc,rot=tools['apply_action'](baseline,action)
        assert same(observed,{'location':loc,'rotation':rot})
    finally: tools['call_tool']=raw
    # Restore only after the failed step's actual pose has been read and checked.
    raw('restore_pose',{'name':case})
    assert same(tools['get_camera_pose'](),baseline)
    result.setdefault('stages',{}).setdefault('3.3',{})['non_render_checks']={'result':'PASS','reset_render_false_twice':resets,'invalid_validate_preview_step_rejected':True,'baseline_restored':True,'connection_error':connection_error,'local_score_check':scores,'preview_pre_render_failure':failed_preview,'step_pre_render_failure':step_error,'step_error_pose':observed,'step_failure_does_not_roll_back':True,'failure_injected_before_renderer':True}
    report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print('3.3 non-render checks PASS; rendering/preview/step images remain separate checks')


def check(run_id,incoming=None):
    from PIL import Image, ImageChops, ImageStat
    if not __import__('re').fullmatch(r'lmh-photo-\d{8}-[a-f0-9]{10}',run_id): raise ValueError('Invalid run ID')
    directory=ROOT/'test-results'/run_id
    report=directory/'verification.json'
    result=json.loads(report.read_text(encoding='utf-8'))
    source=Path(incoming).resolve() if incoming else directory/'images'
    if source.parent!=directory.resolve(): raise ValueError('Image directory outside the current test run')
    expected={r['filename'] for r in result['renders']}
    if {p.name for p in source.iterdir()}!=expected: raise RuntimeError('Missing or unexpected downloaded files')
    metadata=[]; pictures={}
    for render in result['renders']:
        p=source/render['filename']
        with Image.open(p) as im:
            if im.format!='PNG' or im.size!=(512,512): raise RuntimeError('Invalid render format/size')
            im.verify()
        with Image.open(p) as im:
            im.load();pictures[render['remote_path']]=im.convert('RGB').copy()
            metadata.append({'filename':p.name,'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),
                             'size':list(im.size),'render_time':im.info.get('RenderTime')})
    a,b=pictures[result['view_a']],pictures[result['view_b']]
    difference=ImageStat.Stat(ImageChops.difference(a,b)).mean
    assert sum(difference)>1,'Different camera renders unexpectedly identical'
    tools=load_tools()
    final=directory/'images'
    if incoming:
        final.mkdir(exist_ok=True)
        for name in expected:
            destination=final/name
            if destination.exists():
                if destination.read_bytes()!=(source/name).read_bytes(): raise RuntimeError('Existing image differs; refusing overwrite')
                (source/name).unlink()
            else: (source/name).rename(destination)
    local=lambda remote:str(final/PureWindowsPath(remote).name)
    score_same=tools['score'](local(result['view_a']),local(result['view_a']))
    score_different=tools['score'](local(result['view_a']),local(result['view_b']))
    result['local_scores']={'identical':score_same,'different_view':score_different}
    if result['stages'].get('3.3',{}).get('preview'):
        preview=result['stages']['3.3']['preview']
        try: tools['score'](preview['frame'],local(result['view_a']))
        except tools['ToolError'] as e: result['raw_remote_path_score_error']=str(e)
        else: raise RuntimeError('Remote path unexpectedly exists locally; ambiguous scoring input')
        result['local_scores'].update(preview=tools['score'](local(preview['frame']),local(result['view_a'])),step=tools['score'](local(result['stages']['3.3']['step']['frame']),local(result['view_a'])))
    result['images']=metadata;result['mean_channel_difference']=difference
    result['stages']['3.2']['result']='PASS'
    if result['stages'].get('3.3',{}).get('preview'):
        result['stages']['3.3']['result']='SUCCESS_PATH_PASS_WITH_DOCUMENTED_LMH_FAILURE_SEMANTICS'
        result['result']='COMPLETED_WITH_LMH_ISSUES'
    else: result['result']='STAGE_3_2_PASS_AWAITING_HIGH_LEVEL'
    report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'result':result['result'],'scores':result['local_scores'],'images':metadata},ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('run')
    for command in ('render','high-level','logic'):
        sub.add_parser(command).add_argument('--run-id',required=True)
    p=sub.add_parser('check');p.add_argument('--run-id',required=True);p.add_argument('--incoming')
    args=parser.parse_args()
    if args.command=='run': execute()
    elif args.command=='logic': logic_phase(args.run_id)
    elif args.command in ('render','high-level'): render_phase(args.run_id,args.command=='high-level')
    else: check(args.run_id,args.incoming)
