"""Basic photography state machine; all external operations are injected."""

from copy import deepcopy
from dataclasses import asdict, dataclass, field
import json
import math
import os
from pathlib import Path
import uuid
import time

BOUNDARY_EPSILON = 1e-9


class AgentFault(Exception):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def number(value, name, low=None, high=None):
    try:
        finite = not isinstance(value,bool) and isinstance(value,(int,float)) and math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise AgentFault('INVALID_INPUT', name+' must be a finite number')
    if low is not None and value < low or high is not None and value > high:
        raise AgentFault('INVALID_INPUT', name+' outside allowed range')
    return float(value)


def pose(value):
    if not isinstance(value, dict):
        raise AgentFault('INVALID_POSE', 'Pose must be an object')
    out = {}
    for key in ('location', 'rotation'):
        v = value.get(key)
        if not isinstance(v, (list, tuple)) or len(v) != 3:
            raise AgentFault('INVALID_POSE', 'Pose requires three '+key+' values')
        out[key] = [number(x, key) for x in v]
    return out


def same_pose(a, b):
    return all(abs(x-y) <= 1e-5 for k in ('location', 'rotation') for x, y in zip(pose(a)[k], pose(b)[k]))


@dataclass(frozen=True)
class Composition:
    subject: str
    center: tuple
    height_ratio: float
    view_angle: str = ''
    camera_height: str = ''

    @classmethod
    def parse(cls, obj):
        if not isinstance(obj, dict):
            raise AgentFault('INVALID_MODEL_OUTPUT', 'Composition must be an object')
        if not isinstance(obj.get('subject'), str) or not obj['subject'].strip():
            raise AgentFault('INVALID_MODEL_OUTPUT', 'Missing composition subject')
        c = obj.get('center')
        if not isinstance(c, (list, tuple)) or len(c) != 2:
            raise AgentFault('INVALID_MODEL_OUTPUT', 'Missing measured center; no default observation')
        for key in ('view_angle', 'camera_height'):
            if key in obj and not isinstance(obj[key], str):
                raise AgentFault('INVALID_MODEL_OUTPUT', key+' must be a string')
        return cls(obj['subject'], tuple(number(x, 'center', 0, 1) for x in c),
                   number(obj.get('height_ratio'), 'height_ratio', 0, 1),
                   obj.get('view_angle', ''), obj.get('camera_height', ''))

    def goal(self):
        return {'subject': self.subject, 'target_center': list(self.center),
                'target_height_ratio': self.height_ratio,
                'view_angle': self.view_angle, 'camera_height': self.camera_height}


@dataclass
class Config:
    max_iterations: int = 4
    patience: int = 3
    composition_tolerance: float | None = None  # Legacy explicit absolute-tolerance alias.
    improvement_epsilon: float = .0001
    route: str = 'basic'
    requirements: tuple = ('center', 'height_ratio')
    center_tol: float = .02
    size_tol_rel: float = .08
    size_tol_abs: float = .01
    step_policy: dict = field(default_factory=lambda:{'mode':'adaptive'})

    def __post_init__(self):
        for name, lower in [('max_iterations', 0), ('patience', 1)]:
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int) or v < lower:
                raise AgentFault('INVALID_CONFIG', name+' must be an integer >= '+str(lower))
        if self.composition_tolerance is not None:
            number(self.composition_tolerance, 'composition_tolerance', 0)
            if (self.center_tol,self.size_tol_rel,self.size_tol_abs) != (.02,.08,.01):
                raise AgentFault('INVALID_CONFIG','Do not mix legacy composition_tolerance with split tolerances')
            self.center_tol = self.size_tol_abs = self.composition_tolerance
            self.size_tol_rel = 0
        for name, upper in [('center_tol',.5),('size_tol_abs',.5),('size_tol_rel',1.)]:
            value = number(getattr(self,name),name,0)
            if value >= upper:
                raise AgentFault('INVALID_CONFIG',name+' must be below '+str(upper))
        if not isinstance(self.step_policy,dict) or set(self.step_policy)-{'mode','dolly_max'}:
            raise AgentFault('INVALID_CONFIG','HK step_policy currently exposes mode and dolly_max only')
        if self.step_policy.get('mode','adaptive') not in ('adaptive','fixed'):
            raise AgentFault('INVALID_CONFIG','step_policy.mode must be adaptive or fixed')
        if 'dolly_max' in self.step_policy:
            maximum = number(self.step_policy['dolly_max'],'dolly_max',.05)
            if self.step_policy.get('mode') == 'fixed' and maximum != .5:
                raise AgentFault('INVALID_CONFIG','fixed mode always uses dolly 0.5')
        self.step_policy = deepcopy(self.step_policy)
        number(self.improvement_epsilon, 'improvement_epsilon', 0, 1)
        if not isinstance(self.requirements, (list, tuple)) or not all(isinstance(x, str) for x in self.requirements):
            raise AgentFault('INVALID_CONFIG', 'requirements must be a list of names')

    def translator_options(self):
        return {'center_tol':self.center_tol,'size_tol_rel':self.size_tol_rel,
                'size_tol_abs':self.size_tol_abs,'step_policy':deepcopy(self.step_policy)}

    def composition_limits(self, target_height):
        return {'center':self.center_tol,'height_ratio':max(self.size_tol_abs,self.size_tol_rel*target_height)}


class Agent:
    def __init__(self, *, tools, analyzer, executor, images, scene, case_id,
                 subject, target, output, config=None):
        self.tools, self.analyzer, self.executor, self.images = tools, analyzer, executor, images
        self.scene, self.case_id = deepcopy(scene), case_id
        self.subject, self.target = subject, str(target)
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        self.config = config or Config()
        self.state = {'status': 'CREATED', 'stop_reason': None, 'iterations': 0,
                      'no_improvement': 0, 'current': None, 'best': None,
                      'target_composition': None, 'actions': [], 'errors': [],
                      'image_coordinates': 'top-left origin; X right; Y down; confirmed by LMH 2026-11-26',
                      'case_id': case_id, 'run_id': 'hk-'+uuid.uuid4().hex[:12],
                      'subject': subject, 'config': asdict(self.config),
                      'composition_boundary_epsilon': BOUNDARY_EPSILON,
                      'lmh_source': tools.identity, 'photographic_success_verified': False}
        if hasattr(executor, 'bind_task'):
            executor.bind_task(self.state['run_id'], case_id)

    def clean(self, obj):
        def json_safe(value):
            if isinstance(value, float) and not math.isfinite(value):
                return {'invalid_number': str(value)}
            if isinstance(value, dict):
                return {k: json_safe(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return [json_safe(v) for v in value]
            return value
        text = json.dumps(json_safe(obj), ensure_ascii=False, allow_nan=False)
        key = os.environ.get('DASHSCOPE_API_KEY')
        if key:
            text = text.replace(key, '[REDACTED]')
        return text

    def log(self, event, **fields):
        entry = {'event': event, 'iteration': self.state['iterations'], **fields,
                 'case_id': self.case_id, 'run_id': self.state['run_id']}
        with (self.output/'events.jsonl').open('a', encoding='utf-8') as f:
            f.write(self.clean(entry)+'\n')
        summary = ''
        if event == 'observation':
            v = fields['snapshot']
            summary = f" capture={v['capture_id']} score={v['score']} location={v['pose']['location']}"
        elif event == 'analysis':
            a = fields['analysis']
            summary = ' '+self.clean({'current': a.get('current'), 'target': a.get('target')})
        elif event == 'step_requested':
            summary = ' '+self.clean(fields['action'])
        elif event == 'validation':
            summary = ' '+self.clean(fields['verdict'])
        elif event == 'stop':
            summary = ' '+fields['reason']
        print(f"[{self.state['iterations']}] {event}{summary}", flush=True)

    def persist(self):
        temporary = self.output/'result.json.part'
        temporary.write_text(self.clean(self.state), encoding='utf-8')
        temporary.replace(self.output/'result.json')

    def stop(self, reason, error=None):
        self.state.update(status='STOPPED', stop_reason=reason)
        if error is not None:
            self.state['errors'].append({'reason': reason, 'message': str(error)})
        self.log('stop', reason=reason, error=str(error) if error is not None else None)
        self.persist()
        return self.state

    def accept(self, capture):
        if capture.get('run_id', self.state['run_id']) != self.state['run_id'] or capture.get('case_id', self.case_id) != self.case_id:
            raise AgentFault('INVALID_CAPTURE', 'Capture belongs to another task or case')
        actual = pose(self.executor.read_pose())
        if not same_pose(actual, capture['pose']):
            raise AgentFault('POSE_IMAGE_MISMATCH', 'Returned pose differs from readback')
        image = self.images.acquire(capture)
        started = time.monotonic()
        value = number(self.tools.score(image['path'], self.target), 'score', 0, 1)
        current = {'capture_id': capture['capture_id'], 'pose': actual, 'image': image,
                   'score': value, 'score_seconds': time.monotonic()-started, 'composition': None, 'valid': True}
        self.state['current'] = current
        best = self.state['best']
        if best is None or value > best['score']:
            if best is None or value > best['score']+self.config.improvement_epsilon:
                self.state['no_improvement'] = 0
            else:
                self.state['no_improvement'] += 1
            self.state['best'] = deepcopy(current)
        else:
            self.state['no_improvement'] += 1
        self.log('observation', snapshot=current, best_capture_id=self.state['best']['capture_id'])
        self.persist()

    def validate_action(self, action):
        try:
            actual = pose(self.executor.read_pose())
        except Exception as e:
            self.state['current'] = {'pose': None, 'image': None, 'score': None, 'composition': None, 'valid': False}
            raise AgentFault('POSE_UNKNOWN', str(e)) from e
        if not same_pose(actual, self.state['current']['pose']):
            self.state['current'] = {'pose': actual, 'image': None, 'score': None, 'composition': None, 'valid': False}
            raise AgentFault('POSE_CHANGED_BEFORE_ACTION', 'Observation no longer matches current camera')
        if not isinstance(action, dict) or action.get('name') not in self.tools.motion_units:
            raise AgentFault('INVALID_ACTION', 'Expected one supported motion; stop is not executable')
        number(action.get('value'), 'action.value')
        if action.get('unit') != self.tools.motion_units[action['name']]:
            raise AgentFault('INVALID_ACTION', 'Action requires an explicit matching unit')
        scene = deepcopy(self.scene)
        current_pose = pose(self.state['current']['pose'])
        verdict = self.tools.validate(self.case_id, action, scene=scene, current_pose=current_pose)
        self.log('validation', action=action, verdict=verdict, pose=current_pose)
        if not verdict.get('ok'):
            raise AgentFault('ACTION_REJECTED', verdict.get('reason', 'Validation rejected action'))
        return verdict

    def uncertain_execution(self, reason, error):
        # Even an unchanged readback cannot prove an old frame is fresh.
        self.state['current'] = {'pose': None, 'image': None, 'score': None,
                                 'composition': None, 'valid': False}
        try:
            self.state['current']['pose'] = pose(self.executor.read_pose())
        except Exception as read_error:
            return self.stop('POSE_UNKNOWN', f'{error}; readback failed: {read_error}')
        if reason in ('EXECUTION_OR_IMAGE_FAILED', 'USER_STOPPED') and self.state['actions']:
            self.state['actions'][-1].update(error=str(error), after=deepcopy(self.state['current']))
        return self.stop(reason, error)

    def preview_checked(self, action):
        """Optional trial API. It does not replace the committed observation."""
        if not self.state['current'] or not self.state['current']['valid']:
            raise AgentFault('INVALID_STATE', 'Preview needs a valid observation')
        try:
            self.validate_action(action)
        except Exception as e:
            self.stop(getattr(e, 'reason', 'PREVIEW_VALIDATION_FAILED'), e)
            return None
        before = deepcopy(self.state['current'])
        failure, result = None, None
        try:
            result = self.executor.preview(action, self.case_id)
        except Exception as e:
            failure = e
        try:
            restored = same_pose(self.executor.read_pose(), before['pose'])
        except Exception as e:
            self.state['current'] = {'pose': None, 'image': None, 'score': None, 'composition': None, 'valid': False}
            self.stop('POSE_UNKNOWN', e)
            return None
        if not restored:
            self.uncertain_execution('PREVIEW_NOT_RESTORED', failure or 'Preview changed committed pose')
            return None
        if failure is not None:
            self.stop('PREVIEW_FAILED_RESTORED', failure)
            return None
        try:
            candidate = self.images.acquire(result)
        except Exception as e:
            self.stop('PREVIEW_IMAGE_FAILED_RESTORED', e)
            return None
        self.log('preview', candidate=candidate, candidate_pose=result['pose'], restored=True)
        return candidate

    def analyze_current(self):
        """Measure the currently accepted image pair; shared with explicit rehearsal."""
        current = self.state['current']
        if not current or not current['valid']:
            raise AgentFault('INVALID_STATE', 'Analysis requires a valid current image')
        try:
            started = time.monotonic()
            analysis = self.analyzer.analyze(current['image']['path'], self.target, self.subject)
        except Exception:
            self.log('analysis_rejected', raw_output=getattr(self.analyzer, 'last_output', None))
            raise
        analysis_seconds = time.monotonic()-started
        self.log('analysis', capture_id=current['capture_id'], analysis=analysis, seconds=analysis_seconds)
        if analysis.get('unsupported_requirements'):
            raise AgentFault('UNSUPPORTED_REQUIREMENT', 'Unsupported photographic requirement')
        measured = Composition.parse(analysis.get('current'))
        target = Composition.parse(analysis.get('target'))
        if measured.subject != self.subject or target.subject != self.subject:
            raise AgentFault('SUBJECT_MISMATCH', 'Analysis subject differs from this task')
        current['composition'] = asdict(measured)
        self.state['target_composition'] = asdict(target)
        current['composition_error'] = {'horizontal': abs(measured.center[0]-target.center[0]),
                                        'vertical': abs(measured.center[1]-target.center[1]),
                                        'height_ratio': abs(measured.height_ratio-target.height_ratio)}
        current['composition_tolerances'] = self.config.composition_limits(target.height_ratio)
        if self.state['best']['capture_id'] == current['capture_id']:
            self.state['best'] = deepcopy(current)
        self.log('composition_evaluated', snapshot=current, target=asdict(target),
                 analysis_seconds=analysis_seconds, best_capture_id=self.state['best']['capture_id'])
        self.persist()
        return measured, target

    def initialize(self):
        """Shared task initialization for the decision loop and explicit-action API."""
        self.state['status'] = 'RUNNING'
        try:
            target_image = self.images.freeze(self.target, 'LOCAL_TASK_TARGET_NOT_A_NEW_RENDER', 'target')
            self.state['target_image'] = target_image
            self.target = target_image['path']
        except Exception as e:
            self.stop(getattr(e, 'reason', 'INITIALIZATION_OR_INPUT_FAILED'), e)
            return False
        try:
            self.accept(self.executor.observe())
        except Exception as e:
            reason = 'USER_STOPPED' if isinstance(e, AgentFault) and e.reason == 'USER_STOPPED' else 'INITIALIZATION_OR_IMAGE_FAILED'
            self.uncertain_execution(reason, e)
            return False
        return True

    def execute_action(self, action):
        """One validated execution, shared by model decisions and manual rehearsal."""
        if self.state['status'] != 'RUNNING' or not self.state['current'] or not self.state['current']['valid']:
            raise AgentFault('INVALID_STATE', 'Action needs an active valid observation')
        if self.state['iterations'] >= self.config.max_iterations:
            raise AgentFault('MAX_ITERATIONS', 'Explicit action exceeds the task budget')
        try:
            verdict = self.validate_action(action)
            if hasattr(self.analyzer, 'ensure_feedback_budget'):
                self.analyzer.ensure_feedback_budget()
        except Exception as e:
            self.stop(getattr(e, 'reason', 'ACTION_REJECTED'), e)
            return False
        current = deepcopy(self.state['current'])
        self.state['actions'].append({'action': deepcopy(action), 'validation': verdict, 'before': current})
        self.state['iterations'] += 1
        self.log('step_requested', action=action)
        self.state['current'] = {'pose': None, 'image': None, 'score': None, 'composition': None, 'valid': False}
        self.persist()
        try:
            self.accept(self.executor.step(action, self.case_id))
        except Exception as e:
            reason = 'USER_STOPPED' if isinstance(e, AgentFault) and e.reason == 'USER_STOPPED' else 'EXECUTION_OR_IMAGE_FAILED'
            self.uncertain_execution(reason, e)
            return False
        self.state['actions'][-1]['after'] = deepcopy(self.state['current'])
        self.persist()
        return True

    def run(self):
        if self.config.route != 'basic':
            return self.stop('SCRIPTED_NOT_IMPLEMENTED' if self.config.route == 'scripted' else 'UNKNOWN_ROUTE')
        if not self.config.requirements or set(self.config.requirements)-{'center', 'height_ratio'}:
            return self.stop('UNSUPPORTED_REQUIREMENT')
        if not self.initialize():
            return self.state
        try:
            while True:
                current = self.state['current']
                try:
                    measured, target = self.analyze_current()
                except Exception as e:
                    return self.stop(getattr(e, 'reason', 'ANALYSIS_FAILED'), e)
                errors = {'center': max(abs(x-y) for x, y in zip(measured.center, target.center)),
                          'height_ratio': abs(measured.height_ratio-target.height_ratio)}
                limits = self.config.composition_limits(target.height_ratio)
                if all(errors[k] <= limits[k] + BOUNDARY_EPSILON for k in self.config.requirements):
                    return self.stop('BASIC_COMPOSITION_SATISFIED')
                if self.state['iterations'] >= self.config.max_iterations:
                    return self.stop('MAX_ITERATIONS')
                if self.state['no_improvement'] >= self.config.patience:
                    return self.stop('NO_IMPROVEMENT')
                goal = target.goal()
                if 'center' not in self.config.requirements:
                    goal['target_center'] = list(measured.center)
                if 'height_ratio' not in self.config.requirements:
                    goal['target_height_ratio'] = measured.height_ratio
                translated = self.tools.goal_to_actions(goal, list(measured.center), measured.height_ratio,
                    max_actions=1, explain=True, **self.config.translator_options())
                self.log('translation', result=translated, controls=self.config.translator_options())
                if not isinstance(translated, dict) or translated.get('status') not in {'ok', 'satisfied', 'invalid', 'unsupported'}:
                    return self.stop('INVALID_TRANSLATION_RESULT')
                if translated['status'] == 'invalid':
                    return self.stop('TRANSLATOR_INVALID_INPUT', translated.get('reason'))
                if translated['status'] == 'unsupported':
                    return self.stop('UNSUPPORTED_REQUIREMENT', translated.get('reason'))
                actions = translated.get('actions')
                if not isinstance(actions, list) or (translated['status'] == 'satisfied' and actions):
                    return self.stop('INVALID_TRANSLATION_RESULT')
                if not actions:
                    return self.stop('TRANSLATOR_NO_ACTION')
                if not isinstance(actions, list) or len(actions) != 1:
                    return self.stop('INVALID_ACTION', 'Translator must return at most one motion')
                action = actions[0]
                if not self.execute_action(action):
                    return self.state
        except Exception as e:
            return self.stop(getattr(e, 'reason', 'INITIALIZATION_OR_INPUT_FAILED'), e)
