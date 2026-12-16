"""Local Blender execution via the official LMH transport and validation."""
from contextlib import contextmanager
from copy import deepcopy
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from PIL import Image

from .core import same_pose
from .adapters import LMHTools
from .local_audit import ExperimentFault

DEV = Path(__file__).resolve().parents[1]


def read(p):return json.loads(p.read_text(encoding='utf8'))
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()


def blender(base,mode,path,log):
    args=['--threads','8',str(base/'scene.blend'),'--python',str(DEV/'scripts/semantic_worker.py'),'--',mode,str(path)]
    payload=base64.b64encode(json.dumps(args).encode()).decode()
    wrapper=str(DEV/'scripts/run-local-blender.ps1').replace("'","''")
    script="$items=ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"+payload+"'))); & '"+wrapper+"' @items; exit $LASTEXITCODE"
    env={k:v for k,v in os.environ.items() if not k.startswith(('DASHSCOPE_','MCP_','COACH_VLM_','LMH_ENABLE_SCRIPTED'))}
    with log.open('wb') as stream:
        return subprocess.run([shutil.which('pwsh') or 'powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand',base64.b64encode(script.encode('utf-16-le')).decode()],
            cwd=DEV,env=env,stdout=stream,stderr=subprocess.STDOUT,timeout=180).returncode

class LocalCamera:
    def __init__(self, audit, budget, task):
        self.audit, self.budget, self.task = audit, budget, task
        self.current = deepcopy(task['initial_camera'])
        self.sequence = self.successful_renders = 0
        self.unknown = False
        self.capture_rows = []
        (audit.directory / 'executions').mkdir()
        self.audit.camera = self

    def read_pose(self):
        if self.unknown:
            raise ExperimentFault('POSE_UNKNOWN', 'Last local operation has no trustworthy pose receipt.')
        return deepcopy(self.current['pose'])

    def dispatch(self,operation,*,desired=None,render=False):
        self.read_pose()
        if render:self.budget.reserve('renders')
        self.sequence+=1
        d=self.audit.directory/'executions'/f'op-{self.sequence:02}'
        d.mkdir()
        req=dict(operation=operation,previous=self.current,pose=desired,render=render,safety=self.task['safety'],scene_sha256=self.task['scene_sha256'])
        req['subject_binding'] = self.task.get('subject_binding')
        (d/'request.json').write_text(json.dumps(req),encoding='utf8')
        self.audit.event('operation',request=req['operation'],before=self.current,desired=desired,budget=self.budget.snapshot())
        self.unknown=True
        rc=blender(Path(self.task['base']),'worker',d/'request.json',d/'blender.log')
        if not (d/'camera.json').exists():raise ExperimentFault('POSE_UNKNOWN',str(d))
        receipt=read(d/'camera.json')
        self.audit.event('readback',receipt=receipt,exit_code=rc)
        if not same_pose(self.current['pose'],receipt['before']['pose']):raise ExperimentFault('POSE_UNKNOWN','inconsistent worker start')
        if receipt['after']['lens_mm'] != self.current['lens_mm']:
            raise ExperimentFault('POSE_UNKNOWN','Lens mismatch')
        if render and not same_pose(self.current['pose'],receipt['after']['pose']):
            raise ExperimentFault('POSE_UNKNOWN','Camera moved during render')
        self.current=receipt['after'];self.unknown=False
        if rc or (desired and not same_pose(desired,self.read_pose())):raise ExperimentFault('EXECUTION_FAILED',str(d))
        if render:
            img=d/'current.png'
            with Image.open(img) as decoded:
                decoded.load()
                if decoded.size!=tuple(self.task['size']) or decoded.format!='PNG' or digest(img)!=receipt['image_sha256']:
                    raise ExperimentFault('IMAGE_CHANGED',str(img))
            self.successful_renders+=1
            self.capture_rows.append(dict(image=str(img),camera=self.current,sha256=digest(img),seconds=receipt['render_seconds']))
        return receipt,d


class RecordingTools(LMHTools):
    def __init__(self, audit, budget):
        super().__init__()
        self.audit, self.budget = audit, budget

    def goal_to_actions(self, goal, current_center=None, current_height_ratio=None, **options):
        result = super().goal_to_actions(goal, current_center, current_height_ratio, **options)
        dx, dy = [goal['target_center'][i] - current_center[i] for i in range(2)]
        dh = goal['target_height_ratio'] - current_height_ratio
        self.audit.event('lmh_translation', actual_input={'goal': goal, 'current_center': current_center,
            'current_height_ratio': current_height_ratio, **options}, actual_output=result,
            calculation_inputs={'dx': dx, 'dy': dy, 'dh': dh,
                'default_policy': self.ns['_STEP_POLICY_DEFAULTS'],
                'pan_proportional': self.ns['_STEP_POLICY_DEFAULTS']['k_pan'] * abs(dx),
                'tilt_proportional': self.ns['_STEP_POLICY_DEFAULTS']['k_tilt'] * abs(dy)},
            source='formal LMH function; no local policy replacement')
        return result

    def validate(self, *args, **kwargs):
        self.budget.reserve('candidate_attempts')
        result = super().validate(*args, **kwargs)
        self.audit.event('formal_lmh_validate', action=args[1], current_pose=kwargs.get('current_pose'), result=result)
        return result


class BasicExecutor:
    def __init__(self, tools, camera, task, context):
        self.context = Path(context)
        self.tools, self.camera, self.task = tools, camera, task
        self.run_id = None

    def bind_task(self, run_id, case_id):
        if self.run_id is not None or case_id != self.task['case_id']:
            raise ExperimentFault('INVALID_STATE', 'One independent executor per task.')
        self.run_id = run_id

    def read_pose(self):
        return self.camera.read_pose()

    @contextmanager
    def tool_context(self):
        ns = self.tools.ns
        old = ns['HERE'], ns['MANIFEST_PATH']
        context = self.context
        ns['HERE'], ns['MANIFEST_PATH'] = str(context), str(context / 'data/manifest.csv')
        original_validate = ns['validate']
        def audited_validate(*args, **kwargs):
            result = original_validate(*args, **kwargs)
            self.camera.audit.event('lmh_high_level_validate', inputs=args, current_pose=kwargs.get('current_pose'), result=result)
            return result
        ns['validate'] = audited_validate
        try:
            with self.tools.transport(self.call) as transport:
                yield transport
        finally:
            ns['HERE'], ns['MANIFEST_PATH'] = old
            ns['validate'] = original_validate

    def call(self, name, arguments=None):
        arguments = arguments or {}
        self.camera.audit.event('lmh_transport_call', tool=name, arguments=arguments)
        if name == 'get_camera_pose':
            return self.read_pose()
        if name == 'set_camera_pose':
            self.camera.dispatch('set_pose', desired={'location': [arguments[k] for k in ('x', 'y', 'z')],
                'rotation': [arguments[k] for k in ('rx', 'ry', 'rz')]})
            return {'ok': True}
        if name == 'render_image':
            reply, directory = self.camera.dispatch('render', render=True)
            return {'path': reply['image']}
        raise ExperimentFault('UNSUPPORTED_LOCAL_TOOL', name)

    def capture(self, reply):
        return {'capture_id': f'{self.run_id}-{self.camera.successful_renders:03d}', 'run_id': self.run_id,
            'case_id': self.task['case_id'], 'frame': reply['frame'], 'pose': self.read_pose(),
            'source': 'REAL_LOCAL_BLENDER_NEW_RENDER'}

    def observe(self):
        with self.tool_context() as ns:
            result = ns['reset'](self.task['case_id'], run_id=self.run_id)
        return self.capture(result)

    def step(self, action, case_id):
        if action['name'] not in self.task.get('allowed_actions', ['pan','tilt','dolly']):
            raise ExperimentFault('SAFETY_REJECTED', 'Action not enabled for this case')
        self.camera.budget.reserve('actions')
        with self.tool_context() as ns:
            result = ns['step'](action, base_id=case_id, run_id=self.run_id)  # validate stays enabled.
        return self.capture(result)
