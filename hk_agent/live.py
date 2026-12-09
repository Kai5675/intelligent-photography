"""Serial real photography execution over the accepted LMH HTTP/SCP chain."""

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import subprocess
import time

from .adapters import load_scene
from .core import AgentFault, number, pose, same_pose
from .transfer_files import CaptureFiles


class SCPImages(CaptureFiles):
    """Native SCP, strict host-key checks, terminal password prompts, no retries."""
    def __init__(self, directory, remote_directory, size=(512, 512), alias='workstation', timeout=180):
        if not re.fullmatch(r'[A-Za-z0-9_-]+', alias):
            raise AgentFault('INVALID_CONFIG', 'SSH alias must be a simple existing config name')
        super().__init__(directory, remote_directory, size)
        self.alias, self.timeout = alias, timeout

    def download(self, remote, capture_id):
        path, destination, temporary = self.paths(remote, capture_id)
        started = time.monotonic()
        try:
            print('SCP: enter the SSH password in this terminal; input is not stored.', flush=True)
            reply = subprocess.run(['scp', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=15',
                                    '-o', 'NumberOfPasswordPrompts=3',
                                    '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=2',
                                    self.alias+':'+path.as_posix(), str(temporary)], timeout=self.timeout)
            if reply.returncode:
                raise AgentFault('TRANSFER_FAILED', f'SCP exit {reply.returncode}; no retry')
            metadata = self.commit(temporary, destination)
            metadata['seconds_including_manual_auth'] = round(time.monotonic()-started, 4)
            return metadata
        except subprocess.TimeoutExpired as e:
            raise AgentFault('TRANSFER_TIMEOUT', 'SCP timed out; no retry') from e
        finally:
            if temporary.exists():
                temporary.unlink()


def make_image_transfer(method, directory, remote_directory, alias='workstation', **options):
    """Shared transfer_factory entry. SFTP stays optional; no automatic fallback."""
    if method == 'scp':
        return SCPImages(directory, remote_directory, alias=alias, **options)
    if method == 'sftp':
        try:
            from .sftp import SFTPImages
        except ImportError:
            raise AgentFault('SFTP_DEPENDENCY_MISSING', 'Install requirements-sftp.txt in the selected environment') from None
        return SFTPImages(directory, remote_directory, alias=alias, **options)
    raise AgentFault('INVALID_CONFIG', 'Image transfer must be scp or sftp')


def configured_live_executor(tools, config, output, *, transfer='scp', budget=None):
    """One construction path for CLI and Demo; configuration remains authoritative."""
    from .adapters import ROOT
    live = config['live']
    return LiveExecutor(tools, context=ROOT/config['context'], case_id=config['case_id'],
        expected_camera=live['expected_camera'], expected_meshes=live['expected_meshes'],
        remote_root=live['remote_root'], budget=budget,
        transfer_factory=lambda directory: make_image_transfer(
            transfer, Path(output)/'downloads', directory, alias=live['ssh_alias']))


class OpenCVRedFixtureMeasurement:
    """Known HK red cube only: HSV mask + unambiguous connected component."""
    source = 'OPENCV_HK_RED_CUBE_CURRENT_PIXEL_MEASUREMENT_NOT_VLM'

    def measure(self, image, subject, *, include_bounds=False):
        import cv2
        import numpy as np
        if subject != 'red_cube':
            raise AgentFault('UNSUPPORTED_FIXTURE', 'This measurement is only calibrated for the HK red cube')
        rgb = cv2.imdecode(np.frombuffer(Path(image).read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
        if rgb is None:
            raise AgentFault('INVALID_IMAGE', 'OpenCV could not decode the image')
        hsv = cv2.cvtColor(rgb, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (0, 70, 60), (10, 255, 255)) | cv2.inRange(hsv, (170, 70, 60), (179, 255, 255))
        _, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        components = sorted(stats[1:].tolist(), key=lambda s: s[cv2.CC_STAT_AREA], reverse=True)
        height, width = mask.shape
        if not components or components[0][4] < max(16, width*height*.001):
            raise AgentFault('SUBJECT_NOT_MEASURED', 'No reliable HK red-cube component')
        x, y, w, h, area = components[0]
        if (len(components) > 1 and components[1][4] > area*.1) or x == 0 or y == 0 or x+w == width or y+h == height or area/(w*h) < .25:
            raise AgentFault('SUBJECT_AMBIGUOUS', 'Multiple, clipped or fragmented red subjects; refusing a guessed observation')
        result = {'subject': subject, 'center': [(x+(w-1)/2)/width, (y+(h-1)/2)/height], 'height_ratio': h/height}
        if include_bounds:
            result['bounds'] = [x/width, y/height, (x+w)/width, (y+h)/height]
        return result


class LiveExecutor:
    """The same observe/read_pose/step/preview contract as MockExecutor.

    High-level algorithms and authoritative scene resolution remain LMH's.
    A failed operation is never retried or automatically rolled back.
    """
    def __init__(self, tools, *, context, case_id, expected_camera, expected_meshes, transfer_factory,
                 remote_root='D:/Virtual_flat/hk/tests', call=None, audit=None, budget=None):
        self.tools, self.context, self.case_id = tools, Path(context).resolve(), case_id
        self.expected_camera, self.expected_meshes = expected_camera, deepcopy(expected_meshes)
        self.call = call or tools.remote_call
        self.transfer_factory, self.remote_root = transfer_factory, remote_root
        self.audit = audit or (lambda *a, **k: None)
        self.budget = budget
        self.run_id, self.sequence, self.initialized = None, 0, False
        self.committed_pose = None
        manifest = self.context/'data/manifest.csv'
        # HK's independent checks include availability, duplicate IDs and exact mapping.
        with self.scene_context():
            tools.ns['_resolve_scene'](case_id)
            entry = tools.ns['_case_scene_map']()[case_id]
            scene_file = (manifest.parent/entry['scene_config']).resolve()
        self.scene = load_scene(case_id, {case_id: scene_file}, manifest=manifest)
        self.configuration = {'manifest': hashlib.sha256(manifest.read_bytes()).hexdigest(),
                              'scene': hashlib.sha256(scene_file.read_bytes()).hexdigest()}
        self.scene_file, self.manifest = scene_file, manifest

    @contextmanager
    def scene_context(self):
        ns = self.tools.ns
        previous = ns['HERE'], ns['MANIFEST_PATH']
        ns['HERE'], ns['MANIFEST_PATH'] = str(self.context), str(self.context/'data/manifest.csv')
        try:
            yield
        finally:
            ns['HERE'], ns['MANIFEST_PATH'] = previous

    def bind_task(self, run_id, case_id):
        if self.run_id is not None or case_id != self.case_id or not re.fullmatch(r'hk-[a-f0-9]{12}', run_id):
            raise AgentFault('INVALID_CONFIG', 'Executor may be bound to exactly one matching Agent task')
        self.run_id = run_id
        self.remote_directory = self.remote_root.rstrip('/')+'/'+run_id
        self.transfer = self.transfer_factory(self.remote_directory)

    def ensure_scene(self):
        if self.run_id is None:
            raise AgentFault('INVALID_STATE', 'Bind an Agent run before executing')
        self.check_transfer_configuration()
        if hashlib.sha256(self.manifest.read_bytes()).hexdigest() != self.configuration['manifest'] or hashlib.sha256(self.scene_file.read_bytes()).hexdigest() != self.configuration['scene']:
            raise AgentFault('SCENE_CONFIG_CHANGED', 'Manifest/config changed during the task')
        info = self.call('get_scene_info')
        if (info.get('active_camera') != self.expected_camera or info.get('resolution') != [512, 512]
                or info.get('render_engine') not in ('BLENDER_EEVEE', 'BLENDER_EEVEE_NEXT')):
            raise AgentFault('WRONG_REMOTE_SCENE', 'Require the dedicated HK camera and 512x512 scene')
        meshes = {o['name']: o for o in info.get('objects', []) if o.get('type') == 'MESH'}
        for mesh in meshes.values():
            for field in ('location', 'scale'):
                if len(mesh.get(field, [])) != 3:
                    raise AgentFault('WRONG_REMOTE_SCENE', 'Incomplete fixture transform')
                for value in mesh[field]:
                    number(value, 'fixture '+field)
        if set(meshes) != set(self.expected_meshes) or any(
                len(meshes[name].get(field, [])) != 3 or any(abs(a-b) > .005 for a, b in zip(meshes[name][field], expected[field]))
                for name, expected in self.expected_meshes.items() for field in ('location', 'scale')):
            raise AgentFault('WRONG_REMOTE_SCENE', 'HK fixture objects changed; proxy configuration may be stale')
        return info

    def check_transfer_configuration(self):
        if hasattr(self.transfer, 'check_configuration'):
            self.transfer.check_configuration()

    def close(self):
        if hasattr(self, 'transfer') and hasattr(self.transfer, 'close'):
            self.transfer.close()
            self.audit('transfer_closed', stats=getattr(self.transfer, 'stats', {}))

    def read_pose(self):
        return pose(self.call('get_camera_pose'))

    def _validate(self, action, case_id):
        if not self.initialized or case_id != self.case_id:
            raise AgentFault('INVALID_STATE', 'Initialize this case before executing')
        self.ensure_scene()
        actual = self.read_pose()
        if not same_pose(actual, self.committed_pose):
            raise AgentFault('POSE_CHANGED_BEFORE_ACTION', 'Camera differs from the last accepted executor result')
        verdict = self.tools.validate(case_id, action, scene=self.scene, current_pose=actual)
        if not verdict.get('ok'):
            raise AgentFault('ACTION_REJECTED', verdict.get('reason', 'LMH validation failed'))

    def _capture(self, kind, operation, expected_restored=None):
        self.ensure_scene()
        self.sequence += 1
        capture_id = f'{self.run_id}-{kind}-{self.sequence:04d}'
        filename = capture_id+'.png'
        started = time.monotonic()
        rendered_pose = None
        first_pose_read = True
        pose_write_sent = False
        def guarded_call(name, arguments=None):
            nonlocal rendered_pose, first_pose_read, pose_write_sent
            if name in ('set_camera_pose','render_image'):
                self.check_transfer_configuration()
            if name == 'set_camera_pose':
                # Stop before a new operation, never interrupt preview restoration or
                # the capture needed to confirm a camera write already dispatched.
                if not pose_write_sent and hasattr(self.budget, 'before_camera_write'):
                    self.budget.before_camera_write()
                pose_write_sent = True
            if name == 'get_camera_pose' and first_pose_read and kind != 'reset':
                first_pose_read = False
                reply = self.call(name, arguments)
                if not same_pose(pose(reply), self.committed_pose):
                    raise AgentFault('POSE_CHANGED_BEFORE_ACTION', 'Camera changed before the high-level operation')
                return reply
            if name != 'render_image':
                return self.call(name, arguments)
            rendered_pose = self.read_pose()
            if self.budget is not None:
                self.budget.reserve_render()
            reply = self.call(name, arguments)
            if not same_pose(self.read_pose(), rendered_pose):
                raise AgentFault('POSE_CHANGED_DURING_RENDER', 'Render pose changed')
            return reply
        with self.scene_context(), self.tools.transport(guarded_call) as ns:
            reply = operation(ns, filename)
        actual = self.read_pose()
        image_pose = pose(reply['pose'])
        if rendered_pose is None or not same_pose(image_pose, rendered_pose):
            raise AgentFault('POSE_IMAGE_MISMATCH', 'Returned pose differs from the actual render pose')
        if expected_restored is not None:
            if not same_pose(actual, expected_restored):
                raise AgentFault('PREVIEW_NOT_RESTORED', 'Preview readback differs from its baseline')
        elif not same_pose(actual, image_pose):
            raise AgentFault('POSE_IMAGE_MISMATCH', 'High-level result differs from actual camera')
        remote = reply.get('frame')
        expected = PureWindowsPath(self.remote_directory)/filename
        if not isinstance(remote, str) or PureWindowsPath(remote) != expected:
            raise AgentFault('UNSAFE_REMOTE_PATH', 'Returned render path does not match this unique capture')
        tool_seconds = round(time.monotonic()-started, 4)
        self.audit('render_completed', capture_id=capture_id, kind=kind, remote_path=remote, pose=image_pose, tool_seconds=tool_seconds)
        transfer_started = time.monotonic()
        try:
            downloaded = self.transfer.download(remote, capture_id)
        except Exception as error:
            self.audit('transfer_failed', capture_id=capture_id,
                       seconds_including_manual_auth=time.monotonic()-transfer_started,
                       error_type=type(error).__name__)
            raise
        # Do not accept a frame if someone moved the camera during transfer.
        if not same_pose(self.read_pose(), expected_restored if expected_restored is not None else image_pose):
            raise AgentFault('POSE_CHANGED_DURING_DOWNLOAD', 'Camera moved during image transfer')
        capture = {'capture_id': capture_id, 'run_id': self.run_id, 'case_id': self.case_id,
                   'frame': downloaded['path'], 'pose': image_pose, 'remote_path': remote,
                   'source': 'LIVE_BLENDER_RENDER_DOWNLOADED_BY_'+downloaded.get('protocol','scp').upper(), 'transfer': downloaded}
        self.audit('capture_downloaded', capture=capture)
        return capture

    def observe(self):
        if self.initialized:
            raise AgentFault('INVALID_STATE', 'observe resets only once; do not implicitly reset an active task')
        capture = self._capture('reset', lambda ns, fn: ns['reset'](self.case_id, run_id=self.run_id, filename=fn, output_dir=self.remote_directory))
        self.initialized = True
        self.committed_pose = deepcopy(capture['pose'])
        return capture

    def step(self, action, case_id):
        self._validate(action, case_id)
        if self.budget is not None:
            self.budget.reserve_action()
        capture = self._capture('step', lambda ns, fn: ns['step'](action, base_id=case_id, run_id=self.run_id, filename=fn, output_dir=self.remote_directory))
        self.committed_pose = deepcopy(capture['pose'])
        return capture

    def preview(self, action, case_id):
        self._validate(action, case_id)
        baseline = self.read_pose()
        def operation(ns, fn):
            reply = ns['preview'](case_id, action, target=None, run_id=self.run_id, filename=fn, output_dir=self.remote_directory)
            if reply.get('ok') is False or reply.get('note'):
                raise AgentFault('PREVIEW_TOOL_FAILED', reply.get('reason') or reply.get('note'))
            return reply
        return self._capture('preview', operation, expected_restored=baseline)

    def restore_baseline(self):
        self.ensure_scene()
        before = self.read_pose()  # Unknown state is never blindly rolled back.
        with self.scene_context(), self.tools.transport(self.call) as ns:
            ns['reset'](self.case_id, render=False)
        actual = self.read_pose()
        if not same_pose(actual, self.scene['start_pose']):
            raise AgentFault('RESTORE_FAILED', 'Baseline reset readback mismatch')
        self.audit('baseline_restored', before=before, pose=actual, new_image=False)
        self.committed_pose = deepcopy(actual)
        return actual
