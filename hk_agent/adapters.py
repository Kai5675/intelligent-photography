"""LMH local algorithms, bounded model clients and offline execution adapters."""

import base64
from contextlib import contextmanager
from copy import deepcopy
import csv
import hashlib
import io
import inspect
import json
import os
from pathlib import Path
import re
import runpy
import time
import urllib.error
import urllib.request

from .core import AgentFault, Composition, number, pose

ROOT = Path(__file__).resolve().parent.parent


class LMHTools:
    def __init__(self, source=ROOT/'lmh/agent_tools.py'):
        source = Path(source).resolve()
        self.ns = runpy.run_path(str(source))['call_tool'].__globals__
        self.remote_call = self.ns['call_tool']
        # Unbound calls must never accidentally fall through to HTTP.
        self.ns['call_tool'] = self.no_transport
        self.motion_units = self.ns['MOTION_UNITS']
        self.supports_split_tolerances = 'center_tol' in inspect.signature(self.ns['goal_to_actions']).parameters
        self.identity = {'path': str(source), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}

    @staticmethod
    def no_transport(*args, **kwargs):
        raise AgentFault('LIVE_DISABLED', 'No network photography transport is configured')

    def goal_to_actions(self, goal, current_center=None, current_height_ratio=None,
                        max_actions=1, explain=True, *, center_tol=None, size_tol_rel=None,
                        size_tol_abs=None, step_policy=None):
        """HK contract checks; all motion selection stays in the LMH function.

        LMH v3.3 owns split tolerances and adaptive actions. Missing observations
        are never replaced by LMH's compatibility defaults.
        """
        if explain is not True:
            raise AgentFault('INVALID_CONFIG', 'HK translation requires explain=True')
        controls = {k:v for k,v in {'center_tol':center_tol,'size_tol_rel':size_tol_rel,
            'size_tol_abs':size_tol_abs,'step_policy':step_policy}.items() if v is not None}
        if controls and not self.supports_split_tolerances:
            legacy = (center_tol,size_tol_rel,size_tol_abs) == (.05,0,.05) and step_policy == {'mode':'fixed'}
            if not legacy:
                return {'status':'invalid','actions':[],'reason':'Archived v3.2 source requires explicit legacy controls'}
            controls = {}
        try:
            if step_policy is not None and (not isinstance(step_policy,dict) or set(step_policy)-{'mode','dolly_max'}):
                raise AgentFault('INVALID_INPUT','HK exposes only the agreed mode/dolly_max policy controls')
            if type(max_actions) is not int or max_actions <= 0:
                raise AgentFault('INVALID_INPUT', 'max_actions must be a positive integer')
            if not isinstance(goal, dict):
                raise AgentFault('INVALID_INPUT', 'goal must be an object')
            if not {'target_center', 'target_height_ratio'} & goal.keys():
                return self.ns['goal_to_actions'](goal, max_actions=max_actions, explain=True, **controls)
            target = goal.get('target_center')
            current = current_center if current_center is not None else goal.get('current_center')
            for name, vector in [('target_center', target), ('current_center', current)]:
                if not isinstance(vector, (list, tuple)) or len(vector) != 2:
                    raise AgentFault('INVALID_INPUT', name+' requires exactly two measured values')
                for value in vector:
                    number(value, name, 0, 1)
            height = number(goal.get('target_height_ratio'), 'target_height_ratio', 0, 1)
            observed = number(current_height_ratio if current_height_ratio is not None else goal.get('current_height_ratio'), 'current_height_ratio', 0, 1)
        except AgentFault as e:
            return {'status': 'invalid', 'actions': [], 'reason': str(e)}
        try:
            return self.ns['goal_to_actions'](deepcopy(goal), list(current), observed,
                                               max_actions=max_actions, explain=True, **controls)
        except ArithmeticError:
            return {'status':'invalid','actions':[],'reason':'LMH numeric calculation failed; no action executed'}

    def validate(self, *args, **kwargs):
        return self.ns['validate'](*args, **kwargs)

    def score(self, *args):
        return self.ns['score'](*args)

    @contextmanager
    def transport(self, call):
        previous = self.ns['call_tool']
        self.ns['call_tool'] = call
        try:
            yield self.ns
        finally:
            self.ns['call_tool'] = previous


def load_scene(case_id, mapping, manifest=ROOT/'lmh/data/manifest.csv'):
    """Explicit case-to-file map; manifest supplies identity, never guessed paths."""
    if case_id not in mapping:
        raise AgentFault('UNKNOWN_CASE', 'No explicit scene mapping for '+case_id)
    scene = json.loads(Path(mapping[case_id]).read_text(encoding='utf-8'))
    with Path(manifest).open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        required = {'case_id', 'scene', 'scene_config', 'availability'}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise AgentFault('SCENE_MAPPING_MISMATCH', 'Manifest missing required columns: '+', '.join(sorted(missing)))
        rows = {}
        for row in reader:
            case = (row['case_id'] or '').strip()
            if not case:
                continue
            if case in rows:
                raise AgentFault('SCENE_MAPPING_MISMATCH', f'Manifest duplicate case_id {case}: {manifest}')
            rows[case] = row
    row = rows.get(case_id)
    if row is None or row.get('availability') != 'available' or not row.get('scene_config'):
        raise AgentFault('SCENE_MAPPING_MISMATCH', 'Case must have an available manifest scene_config')
    canonical = (Path(manifest).resolve().parent/row['scene_config']).resolve()
    if not canonical.is_relative_to(Path(manifest).resolve().parent.parent) or canonical != Path(mapping[case_id]).resolve():
        raise AgentFault('SCENE_MAPPING_MISMATCH', 'Explicit scene must match authoritative manifest path')
    if row is None or row.get('scene') != scene.get('scene'):
        raise AgentFault('SCENE_MAPPING_MISMATCH', 'Manifest and explicit scene disagree')
    if row.get('scene_version') != scene.get('version'):
        raise AgentFault('SCENE_MAPPING_MISMATCH', 'Manifest and scene versions disagree')
    pose(scene.get('start_pose'))
    # Require these fields so a missing configuration cannot silently bypass LMH checks.
    for field in ('activity_bounds', 'obstacles', 'max_step'):
        if field not in scene:
            raise AgentFault('INVALID_SCENE', 'Missing scene '+field)
    for axis in 'xyz':
        limits = scene['activity_bounds'].get(axis)
        if not isinstance(limits, list) or len(limits) != 2:
            raise AgentFault('INVALID_SCENE', 'Bounds require an interval on each axis')
        lo, hi = [number(x, 'scene bounds') for x in limits]
        if lo > hi:
            raise AgentFault('INVALID_SCENE', 'Bounds interval is reversed')
    for unit in ('degree', 'scene_unit'):
        if number(scene['max_step'].get(unit), 'scene max_step', 0) <= 0:
            raise AgentFault('INVALID_SCENE', 'max_step must be positive')
    if not isinstance(scene['obstacles'], list):
        raise AgentFault('INVALID_SCENE', 'obstacles must be a list')
    for obstacle in scene['obstacles']:
        for name in ('center', 'half_size'):
            v = obstacle.get(name)
            if not isinstance(v, list) or len(v) != 3:
                raise AgentFault('INVALID_SCENE', 'Obstacle requires three '+name+' values')
            for x in v:
                number(x, 'obstacle '+name, 0 if name == 'half_size' else None)
    return scene


class ImageStore:
    """Decode and freeze images by content hash; historical inputs stay untouched."""
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def local_file(path):
        from PIL import Image
        p = Path(path).resolve(strict=True)
        with Image.open(p) as image:
            image.load()
        return str(p)

    def acquire(self, capture):
        pose(capture['pose'])
        if not capture.get('capture_id') or not capture.get('source'):
            raise AgentFault('INVALID_CAPTURE', 'Capture needs identity and provenance')
        frozen = self.freeze(capture['frame'], capture['source'], capture['capture_id'])
        transfer = capture.get('transfer', {})
        if transfer.get('sha256') and transfer['sha256'] != frozen['sha256']:
            raise AgentFault('IMAGE_CHANGED', 'Downloaded image changed before snapshot acceptance')
        return frozen

    def freeze(self, path, provenance, capture_id):
        from PIL import Image
        source = Path(path).resolve(strict=True)
        content = source.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            size, suffix = list(image.size), '.'+image.format.lower()
        destination = self.directory/(digest+suffix)
        if destination.exists():
            if destination.read_bytes() != content:
                raise AgentFault('IMAGE_CHANGED', 'Frozen image content mismatch')
        else:
            with destination.open('xb') as f:
                f.write(content)
        return {'path': str(destination.resolve()), 'sha256': digest, 'size': size,
                'source': provenance, 'source_path': str(source), 'capture_id': capture_id}


class RedFixtureMeasurement:
    """Specific historical red-cube fixture only; never a general subject detector."""
    def measure(self, image, subject):
        from PIL import Image
        if subject != 'red_cube':
            raise AgentFault('UNSUPPORTED_FIXTURE', 'Red fixture only supports subject red_cube')
        with Image.open(image) as im:
            rgb = im.convert('RGB')
            pixels = rgb.load()
            points = [(x, y) for y in range(im.height) for x in range(im.width)
                      if pixels[x, y][0] > 100 and pixels[x, y][0] > 1.25*pixels[x, y][1] and pixels[x, y][0] > 1.2*pixels[x, y][2]]
            if not points:
                raise AgentFault('SUBJECT_NOT_MEASURED', 'No red fixture subject found')
            x0, x1 = min(x for x, y in points), max(x for x, y in points)
            y0, y1 = min(y for x, y in points), max(y for x, y in points)
            return {'subject': subject, 'center': [(x0+x1)/2/im.width, (y0+y1)/2/im.height],
                    'height_ratio': (y1-y0+1)/im.height}


class FixtureModel:
    """Mock model response derived from a labeled test measurement, not a VLM."""
    def __init__(self, measurement=None):
        self.measurement = measurement or RedFixtureMeasurement()

    def compare(self, current, target, subject):
        return {'current': self.measurement.measure(current, subject),
                'target': self.measurement.measure(target, subject),
                'unsupported_requirements': [], 'source': getattr(self.measurement, 'source', 'mock_red_fixture_measurement')}


class PairAnalyzer:
    def __init__(self, model):
        self.model = model
        self.last_output = None

    def ensure_feedback_budget(self):
        """Check availability before a motion; no request is sent or reserved here."""
        if hasattr(self.model, 'ensure_available'):
            self.model.ensure_available()

    def analyze(self, current, target, subject):
        self.last_output = None
        result = self.model.compare(current, target, subject)
        self.last_output = deepcopy(result)
        if not isinstance(result, dict) or not isinstance(result.get('unsupported_requirements', []), list):
            raise AgentFault('INVALID_MODEL_OUTPUT', 'Expected a joint composition object')
        Composition.parse(result.get('current'))
        Composition.parse(result.get('target'))
        return result


class CommercialModel:
    """Joint visual measurement in one call. No tools, code execution or retry."""
    request_limit = 5

    def __init__(self, *, budget, permit_api=False, timeout=60, max_tokens=1536, audit=None, request_guard=None):
        if not permit_api:
            raise AgentFault('API_NOT_AUTHORIZED', 'Hybrid calls require explicit approval')
        if isinstance(budget, bool) or not isinstance(budget, int) or not 1 <= budget <= self.request_limit:
            raise AgentFault('INVALID_CONFIG', f'Hybrid request budget must be 1..{self.request_limit}')
        if not os.environ.get('DASHSCOPE_API_KEY'):
            raise AgentFault('MISSING_API_KEY', 'DASHSCOPE_API_KEY must be set in the process environment')
        number(timeout, 'API timeout', 1, 60)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= 4096:
            raise AgentFault('INVALID_CONFIG', 'max_tokens must be an integer in 1..4096')
        self.budget, self.used = budget, 0
        self.timeout, self.max_tokens, self.audit = timeout, max_tokens, audit
        self.request_guard = request_guard

    def ensure_available(self):
        if self.used >= self.budget:
            raise AgentFault('API_BUDGET_EXHAUSTED', 'No further API request sent')
        if self.request_guard is not None:
            self.request_guard.ensure_api_available()

    def compare(self, current, target, subject):
        prompt = ('Compare the first CURRENT and second TARGET image for the requested subject. '
                  'Measure BOTH compositions from pixels; do not assume a centered subject. '
                  'Image origin is top-left, X right, Y down. Return only JSON: '
                  '{"current":{"subject":"...","center":[x,y],"height_ratio":h,"view_angle":"...","camera_height":"..."},'
                  '"target":{"subject":"...","center":[x,y],"height_ratio":h,"view_angle":"...","camera_height":"..."},'
                  '"unsupported_requirements":[]}. Numbers must be finite in [0,1]. '
                  'Subject must equal the supplied name. Only center and height ratio are controlled in basic mode. '
                  'If the subject cannot be measured, return an error object; do not invent coordinates. Subject: '+subject)
        return self._send_pair(current, target, prompt)

    def _send_pair(self, current, target, prompt):
        self.ensure_available()
        key = os.environ['DASHSCOPE_API_KEY']
        base = os.environ.get('MCP_API_BASE', 'https://dashscope.aliyuncs.com/compatible-mode/v1').rstrip('/')
        if not base.startswith('https://'):
            raise AgentFault('INVALID_CONFIG', 'Commercial API requires HTTPS')
        content = [{'type': 'text', 'text': prompt}]
        for image in (current, target):
            path = Path(image)
            mime = 'image/png' if path.suffix.lower() == '.png' else 'image/jpeg'
            content.append({'type': 'image_url', 'image_url': {'url': 'data:'+mime+';base64,'+base64.b64encode(path.read_bytes()).decode('ascii')}})
        payload = {'model': os.environ.get('MCP_MODEL', 'qwen4-max'), 'temperature': 0,
                   'max_tokens': self.max_tokens, 'messages': [{'role': 'user', 'content': content}]}
        req = urllib.request.Request(base+'/chat/completions', data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json', 'Authorization': 'Bearer '+key})
        if self.request_guard is not None:
            self.request_guard.reserve_api()
        self.used += 1
        if self.audit:
            self.audit('api_request_reserved', request_number=self.used, budget=self.budget,
                       model=payload['model'], max_tokens=self.max_tokens, timeout_seconds=self.timeout,
                       image_sha256={'current':hashlib.sha256(Path(current).read_bytes()).hexdigest(),
                                     'target':hashlib.sha256(Path(target).read_bytes()).hexdigest()})
        started = time.monotonic()

        def audit_error(reason, **details):
            if self.audit:
                self.audit('api_error', request_number=self.used,
                           seconds=round(time.monotonic()-started, 3), reason=reason, **details)

        try:
            with getattr(self, '_open_request', urllib.request.urlopen)(req, timeout=self.timeout) as response:
                status = getattr(response, 'status', None)
                data = json.load(response)
            choice = data['choices'][0]
            if self.audit:
                self.audit('api_response', request_number=self.used, seconds=round(time.monotonic()-started, 3), http_status=status, model=data.get('model'), usage=data.get('usage'), finish_reason=choice.get('finish_reason'), content=choice.get('message', {}).get('content'))
            if choice.get('finish_reason') != 'stop':
                raise AgentFault('MODEL_OUTPUT_TRUNCATED', 'Response did not end normally; no retry')
            text = choice['message']['content']
            if text.strip().startswith('```'):
                text = '\n'.join(text.strip().splitlines()[1:-1])
            result = json.loads(text)
            result['source'] = 'real_vlm_image_pair'
            return result
        except AgentFault:
            raise
        except urllib.error.HTTPError as e:
            # Keep bounded, useful diagnostics, never the request body or headers.
            detail, usage = {}, None
            try:
                body = json.loads(e.read(65536).decode('utf-8'))
                error = body.get('error', body)
                if isinstance(error, dict):
                    for name in ('code', 'type', 'message'):
                        if name in error:
                            text = str(error[name]).replace(key, '[REDACTED]')
                            detail[name] = re.sub(r'data:image/[^\s"<>]+', '[IMAGE_DATA_OMITTED]', text)[:500]
                raw_usage = body.get('usage')
                if isinstance(raw_usage, dict):
                    usage = {k: raw_usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens') if type(raw_usage.get(k)) is int}
            except (OSError, ValueError, TypeError, AttributeError):
                detail = {'body': 'Non-JSON or incomplete error body omitted'}
            audit_error('API_HTTP_ERROR', http_status=e.code, provider_error=detail, usage=usage)
            raise AgentFault('API_HTTP_ERROR', 'HTTP '+str(e.code)+'; no retry') from None
        except (TimeoutError, urllib.error.URLError) as e:
            audit_error('API_CONNECTION_OR_TIMEOUT', error_type=type(e).__name__)
            raise AgentFault('API_CONNECTION_OR_TIMEOUT', type(e).__name__+'; no retry') from None
        except (KeyError, TypeError, IndexError, ValueError):
            audit_error('INVALID_MODEL_JSON')
            raise AgentFault('INVALID_MODEL_JSON', 'Response is not a complete joint composition object') from None


class MockExecutor:
    """Sequential LMH high-level calls over an in-memory camera transport.

    Images are supplied by a replay sequence. They do not geometrically simulate
    the action or certify that Blender would produce the same image.
    """
    def __init__(self, tools, initial_pose, initial_image, outcomes):
        self.tools, self.pose = tools, pose(initial_pose)
        self.image, self.outcomes = str(initial_image), list(outcomes)
        self.epoch, self.read_failure = 0, False
        self.trace = []

    def read_pose(self):
        if self.read_failure:
            raise RuntimeError('Simulated pose readback failure')
        return deepcopy(self.pose)

    def observe(self):
        return self.capture(self.read_pose(), self.image)

    def capture(self, current_pose, image):
        return {'pose': pose(current_pose), 'frame': str(image),
                'capture_id': 'mock-'+str(self.epoch),
                'source': 'SIMULATED_EXECUTION_WITH_HISTORICAL_IMAGE_REPLAY_NOT_A_NEW_RENDER'}

    def call(self, name, args=None):
        args = args or {}
        self.trace.append({'tool': name, 'arguments': deepcopy(args)})
        if name == 'get_camera_pose':
            return self.read_pose()
        if name == 'set_camera_pose':
            self.pose = pose({'location': [args[k] for k in ('x', 'y', 'z')], 'rotation': [args[k] for k in ('rx', 'ry', 'rz')]})
            return {'ok': True}
        if name == 'render_image':
            self.epoch += 1
            if not self.outcomes:
                raise self.tools.ns['ToolError']('Mock replay exhausted')
            outcome = self.outcomes.pop(0)
            self.read_failure = bool(outcome.get('pose_read_error', False))
            if outcome.get('error'):
                raise self.tools.ns['ToolError'](outcome['error'])
            self.image = str(outcome['frame'])
            return {'path': self.image}
        raise AgentFault('UNEXPECTED_MOCK_TOOL', name)

    def step(self, action, case_id):
        with self.tools.transport(self.call) as ns:
            # HK already validated against the current pose and explicit scene.
            result = ns['step'](action, case_id, skip_validate=True)
        return self.capture(result['pose'], result['frame'])

    def preview(self, action, case_id):
        before_image = self.image
        try:
            with self.tools.transport(self.call) as ns:
                result = ns['preview'](case_id, action, target=None, skip_validate=True)
            if result.get('ok') is False or result.get('note'):
                raise AgentFault('PREVIEW_TOOL_FAILED', result.get('reason') or result.get('note'))
            return self.capture(result['pose'], result['frame'])
        finally:
            self.image = before_image
