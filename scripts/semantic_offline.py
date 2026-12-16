"""Isolated reverse quarter-turn acceptance. Synthetic replies, sockets disabled."""
import json
import time

from semantic_lite import (ROOT, Audit, Budget, Camera, Config, HTTPGate, ImageStore, PairAnalyzer,
    RecordedSemantic, RecordingTools, SemanticAgent, Task, backend, blender, digest, load_scene,
    model_environment, offline_network_guard, read)


def fixture(payload, context):
    # Deliberately not an inference or an assessment of these images.
    first = context['request_id'].endswith('-1')
    obj = dict(subject='the entire blue convertible car', center=[.5,.5], height_ratio=.5,
               view_angle='fixture', camera_height='fixture', features='fixture', fully_visible=True)
    data = dict(current=obj,target=obj,view_match='mismatched' if first else 'matched',
                features_match=not first,confidence='high',evidence='offline fixture',
                orbit=dict(direction='ccw' if first else 'none',degrees=90 if first else 0),
                progress='initial' if first else 'improved',effect='fixture',unsupported_requirements=[])
    return dict(choices=[dict(finish_reason='stop',message=dict(content=json.dumps(data)))])


def main():
    work = ROOT/'cases/ba'
    d = work/'inputs/control'
    task = read(d/'task.json')
    ctx = d/'context'
    scene = load_scene('ba',{'ba':ctx/'scenes/waterspeed/scene.json'},ctx/'data/manifest.csv')
    task['allowed_actions'] = ['pan','tilt','dolly'] + (['orbit'] if scene.get('orbit') else [])
    assert scene == task['safety'] and digest(d/'target.png')==task['target_sha256']
    out = ROOT/'quarter-turn'
    audit = Audit(out)
    b = Budget(logical=2,sends=2,actions=1,renders=2)
    camera = Camera(audit,b,task)
    tools = RecordingTools(audit,b)
    executor = backend.BasicExecutor(tools,camera,task,ctx)
    audit.save('experiment_manifest.json',dict(strategy='semantic-lite',live=False,case='ba',
        scene=task['scene_sha256'],target=task['target_sha256'],tool=tools.identity,
        purpose='Synthetic +90 degree tool test, NOT autonomous visual control'))
    gate = HTTPGate(audit,b,live=False,fixture=fixture)
    start = time.monotonic()
    with model_environment(False,'qwen4-max'), offline_network_guard():
        model = RecordedSemantic(audit,gate,budget=2,permit_api=True,max_tokens=4096,request_guard=b)
        agent = SemanticAgent(task=Task('匹配目标水平观察面、主体位置和大小，固定37mm。'),
            tools=tools,analyzer=PairAnalyzer(model),executor=executor,images=ImageStore(out/'frames'),
            scene=scene,case_id='ba',subject=task['visual_subject'],target=d/'target.png',
            output=out/'native',config=Config(route='semantic-lite',max_iterations=1))
        result = agent.run()
    audit.save('captures.json',camera.capture_rows)
    audit.save('run_result.json',dict(reason=result['stop_reason'],budget=b.snapshot(),
        elapsed=time.monotonic()-start,errors=result['errors'],successful_renders=camera.successful_renders))
    assert result['stop_reason']=='SEMANTIC_TASK_SATISFIED' and b.used['actual_network_sends']==0
    requests = [json.loads(line) for line in (out/'model_requests.jsonl').read_text(encoding='utf8').splitlines()]
    sent = [x for x in requests if x['event']=='request']
    assert len(sent)==2 and camera.capture_rows[0]['sha256']!=camera.capture_rows[1]['sha256']
    for req, row in zip(sent,camera.capture_rows):
        assert [x['sha256'] for x in req['actual_images']]==[row['sha256'],task['target_sha256']]
        assert req['model_configuration']['max_tokens']==4096
        assert task['visual_subject'] in req['actual_prompt']
        assert 'camera_world' not in req['actual_prompt'] and 'target_pose' not in req['actual_prompt']
    assert 'orbit' in sent[1]['actual_prompt'] and '90.0' in sent[1]['actual_prompt']
    from pathlib import Path
    if blender(Path(task['base']),'evaluate',out,out/'evaluation.log'):
        raise RuntimeError('Evaluation failed')
    a, z = read(out/'trajectory.json')['rows']
    assert abs((z['azimuth_degrees_0_360']-a['azimuth_degrees_0_360'])%360-90)<1e-4
    assert abs(z['horizontal_radius']-a['horizontal_radius'])<1e-5
    assert a['world_height']==z['world_height'] and z['projection']['full_in_frame']
    print('OFFLINE_TRANSPORT_AND_QUARTER_TURN_OK')


if __name__=='__main__':
    main()
