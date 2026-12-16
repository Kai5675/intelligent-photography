"""One-terminal preparation of the existing A/B/C/D chain; no photography tasks."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import time
import uuid
import webbrowser

from .adapters import ROOT
from .demo_live import CameraLease

WEB_FIRST, WEB_LAST = json.loads((ROOT/'configs/web.json').read_text())['remote']
SCENE = 'D:/Virtual_flat/hk/tests/photo-20261124-24063744f9/scene.blend'
PROJECT_ID = hashlib.sha256(str(ROOT.resolve()).lower().encode()).hexdigest()


def verify_remote(data):
    if data.get('schema')!='hk-live-audit-v1':raise RuntimeError('REMOTE_AUDIT_SCHEMA_MISMATCH')
    if not data.get('scene_exists'):raise RuntimeError('HK_SCENE_MISSING')
    if not data.get('backend_matches'):raise RuntimeError('REMOTE_BACKEND_HASH_CHANGED; do not bypass the original check')
    if data.get('cpu_percent') is None or data['cpu_percent']>85 or data.get('free_memory_mib',0)<2048:
        raise RuntimeError('REMOTE_CPU_OR_MEMORY_BUSY; preserve existing processes')
    gpu=data.get('gpu_free_mib',[])
    if not gpu or min(gpu)<1024:raise RuntimeError('REMOTE_GPU_BUSY_OR_UNKNOWN; require at least 1024 MiB free per device')
    listeners=data.get('listeners',[])
    hk=[p for p in data.get('blender_processes',[]) if p.get('hk')]
    if not listeners:
        if hk:raise RuntimeError('HK_PROCESS_NOT_READY; inspect before starting another instance')
        return None
    pids={p['pid'] for p in listeners}
    if len(pids)!=1 or any(p['address']!='127.0.0.1' for p in listeners):
        raise RuntimeError('REMOTE_PORT_OWNER_OR_BINDING_UNSAFE')
    process=next((p for p in hk if p['pid'] in pids),None)
    if not process or not process.get('owned') or not process.get('scene_matches') or not data.get('launcher_matches'):
        raise RuntimeError('REMOTE_INSTANCE_NOT_VERIFIED; preserve it and inspect manually')
    return process


def same_path(a,b):
    return os.path.normcase(str(Path(a).resolve()))==os.path.normcase(str(Path(b).resolve()))


class Launcher:
    def __init__(self, system, run, scene=SCENE, *, timeout=120, shutdown_timeout=240,
                 clock=time.monotonic, sleep=time.sleep, emit=print):
        if not re.fullmatch(r'D:/Virtual_flat/hk/tests/[A-Za-z0-9-]+/scene\.blend',scene):
            raise RuntimeError('INVALID_HK_SCENE_PATH')
        self.system,self.run,self.scene=system,Path(run),scene
        self.timeout,self.shutdown_timeout=timeout,shutdown_timeout
        self.clock,self.sleep,self.emit=clock,sleep,emit
        self.owned={};self.token=secrets.token_urlsafe(32)
        self.cancelled=lambda:False
        self.state={'schema':'hk-live-launch-v1','run_id':self.run.name,'controller_pid':os.getpid(),
                    'status':'STARTING','owned':self.owned,'remote':None,'url':None,'mode':'default Mock; Live explicitly enabled',
                    'resource_usage':{'model_api_requests':0,'camera_writes':0,'renders':0}}

    def save(self):
        self.run.mkdir(parents=True,exist_ok=True)
        target=self.run/'state.json';temporary=target.with_suffix('.part')
        temporary.write_text(json.dumps(self.state,ensure_ascii=False,indent=2),encoding='utf-8');temporary.replace(target)

    def event(self, text, **fields):
        self.emit(text)
        self.run.mkdir(parents=True,exist_ok=True)
        with (self.run/'lifecycle.jsonl').open('a',encoding='utf-8') as file:
            file.write(json.dumps({'message':text,**fields},ensure_ascii=False)+'\n')
        self.save()

    def wait(self, label, callback):
        deadline=self.clock()+self.timeout
        while self.clock()<deadline:
            if self.cancelled():raise RuntimeError('START_CANCELLED')
            result=callback()
            if result:return result
            self.sleep(.5)
        raise RuntimeError(label+'_TIMEOUT; no automatic restart')

    def identity(self, role, row):
        if row['address']!='127.0.0.1':return False
        info=self.system.process(row['pid'])
        if not info or info['owner']!=self.system.owner:return False
        args=info['args'];exe=Path(info['exe'] or '').name.lower()
        if role=='B':
            return (exe=='ssh.exe' and '-N' in args and 'workstation' in args
                    and '127.0.0.1:13855:127.0.0.1:13854' in args
                    and 'StrictHostKeyChecking=yes' in args
                    and self.system.tunnel_matches(row['pid'],self.config))
        if role=='C':
            return exe in ('python.exe','pythonw.exe') and any(same_path(a,ROOT/'scripts/start-lmh-bridge.py') for a in args[1:] if not a.startswith('-'))
        return exe in ('python.exe','pythonw.exe') and any(args[i:i+2]==['-m','hk_agent.demo'] for i in range(len(args)-1))

    def spawn(self, role, **kwargs):
        if self.cancelled():raise RuntimeError('START_CANCELLED')
        self.owned[role]=self.system.spawn(role,self.run,**kwargs)
        self.save()

    def ensure_local(self, role, port):
        row=self.system.listeners().get(port)
        if row:
            if not self.identity(role,row):raise RuntimeError('LOCAL_'+role+'_PORT_CONFLICT; existing process preserved')
            self.event(role+' REUSED',pid=row['pid'])
            return
        self.spawn(role)
        if role=='B':self.event('B: enter SSH password in the new tunnel window; input is not recorded.')
        def ready():
            if not self.system.healthy_child(role):raise RuntimeError(role+'_PROCESS_EXITED; inspect logs/interactive window')
            candidate=self.system.listeners().get(port)
            if not candidate:return False
            if not self.system.owned_pid(role,candidate['pid']) or not self.identity(role,candidate):
                raise RuntimeError(role+'_PORT_OWNER_CHANGED')
            return candidate
        row=self.wait(role,ready)
        self.event(role+' READY',pid=row['pid'])

    def demo_status(self, port):
        try:return self.system.http(port)
        except Exception:return None

    def valid_demo(self, row, status):
        return (self.identity('D',row) and status and status.get('kind')=='hk-photography-demo-v1'
                and status.get('pid')==row['pid'] and status.get('project_id')==PROJECT_ID
                and status.get('live') and status.get('api_budget')==5 and status.get('action_cap')==4
                and status.get('iterations')==4 and status.get('accepting_tasks'))

    def start(self):
        self.config=self.system.local()
        self.event('[1/6] Local environment OK')
        local=self.system.listeners()
        for port,row in local.items():
            if WEB_FIRST<=port<=WEB_LAST:
                status=self.demo_status(port)
                if status and status.get('project_id')==PROJECT_ID and status.get('busy'):
                    raise RuntimeError('EXISTING_DEMO_BUSY; stop its task first')
        audit=self.system.remote(self.scene)
        self.state['remote_audit']=audit
        instance=verify_remote(audit)
        if not instance:
            if 13855 in local or 9877 in local:
                raise RuntimeError('START_A_REQUIRES_FREE_B_C; inspect and close only your old tunnel/bridge windows first')
            self.spawn('A',scene=self.scene)
            self.event('A: enter SSH password in the new Blender startup window. This window is retained.')
            def remote_ready():
                if not self.system.healthy_child('A'):raise RuntimeError('REMOTE_START_WINDOW_EXITED; inspect its log')
                for file in self.run.glob('remote-blender-start-*.txt'):
                    text=file.read_text(encoding='utf-8-sig',errors='replace')
                    if 'HK_START_FAILED:' in text:raise RuntimeError('REMOTE_START_REFUSED; original safety checks retained')
                    match=re.search(r'HK_LMH_READY pid=(\d+)',text)
                    if match:return int(match[1])
                return False
            pid=self.wait('REMOTE_READY',remote_ready)
            instance=verify_remote(self.system.remote(self.scene))
            if not instance or instance['pid']!=pid:raise RuntimeError('REMOTE_PID_CHANGED; do not replace or stop it')
            self.state['remote']={**instance,'created':True,'retained_on_shutdown':True}
            self.event('[2/6] Remote Blender READY',pid=pid)
        else:
            self.state['remote']={**instance,'created':False,'retained_on_shutdown':True}
            self.event('[2/6] Remote Blender REUSED',pid=instance['pid'])
        self.system.check_config(self.config)
        self.ensure_local('B',13855)
        self.event('[3/6] SSH tunnel READY')
        self.ensure_local('C',9877)
        self.event('[4/6] MCP Bridge READY')
        self.system.check_config(self.config)
        # First bind is not proof: use the actual existing scene/pose readers.
        self.state['camera_pose']=self.system.camera_check(self.run)
        self.event('[5/6] Camera read-only check PASS')
        local=self.system.listeners();chosen=None
        for port in range(WEB_FIRST,WEB_LAST+1):
            row=local.get(port)
            if row:
                status=self.demo_status(port)
                if self.valid_demo(row,status):chosen=port;self.state['demo_reused']=True;break
            elif chosen is None:chosen=port
        if chosen is None:raise RuntimeError(f'NO_FREE_DEMO_PORT_{WEB_FIRST}_{WEB_LAST}')
        self.port=chosen
        if not self.state.get('demo_reused'):
            self.spawn('D',port=chosen,token=self.token)
            def frontend_ready():
                if not self.system.healthy_child('D'):raise RuntimeError('DEMO_PROCESS_EXITED; inspect D.log')
                row=self.system.listeners().get(chosen);status=self.demo_status(chosen)
                if not row or not status:return False
                if not self.system.owned_pid('D',row['pid']) or not self.valid_demo(row,status):
                    raise RuntimeError('DEMO_IDENTITY_MISMATCH')
                return True
            self.wait('DEMO_READY',frontend_ready)
        self.system.close()  # Startup SSH/SFTP auth is not a background daemon.
        self.state.update(status='READY',url='http://127.0.0.1:'+str(chosen))
        self.state['demo_was_ready']=True
        self.event('[6/6] Live Demo READY')
        self.event('Demo URL: '+self.state['url'])
        return self.state['url']

    def shutdown(self):
        self.event('STOP: waiting for current task; no remote Blender stop.')
        stopped=self.state.setdefault('local_stopped',[])
        if ('D' in self.owned and 'D' not in stopped and self.state.get('demo_was_ready')
                and not self.system.healthy_child('D')):
            self.state['status']='STOP_DEFERRED'
            self.event('STOP_DEFERRED: Demo exited unexpectedly; camera/task state is unknown. Dependencies retained for manual inspection.')
            return False
        if 'D' in self.owned and 'D' not in stopped and self.system.healthy_child('D'):
            try:
                row=self.system.listeners().get(self.port)
                if not row or not self.system.owned_pid('D',row['pid']) or not self.identity('D',row):
                    raise RuntimeError('DEMO_PORT_IDENTITY_CHANGED')
                status=self.system.http(self.port,'/hk-demo/drain',self.token)
                deadline=self.clock()+self.shutdown_timeout
                while status.get('busy') and self.clock()<deadline:
                    self.sleep(.5);status=self.system.http(self.port)
                if status.get('busy') or status.get('accepting_tasks'):
                    raise RuntimeError('TASK_STILL_RUNNING')
            except Exception:
                self.state['status']='STOP_DEFERRED'
                self.event('STOP_DEFERRED: task state unknown/busy. Dependencies preserved. Stop in webpage, then request stop again.')
                return False
        elif self.state.get('demo_reused'):
            status=self.demo_status(self.port)
            if status is None or status.get('busy'):
                self.state['status']='STOP_DEFERRED';self.event('STOP_DEFERRED: reused Demo must be idle first.');return False
        for role in ('D','C','B'):
            if role in self.owned and role not in stopped:
                try:self.system.kill(role)
                except Exception:
                    self.state['status']='STOP_DEFERRED'
                    self.event('STOP_DEFERRED: '+role+' identity/termination not confirmed; remaining dependencies retained. Inspect manually.')
                    return False
                stopped.append(role)
                self.event(role+' STOPPED (owned process only)')
        self.system.close()
        self.state['status']='STOPPED'
        self.event('Local owned services stopped. Existing services and remote Blender retained.')
        return True

    def exited_service(self):
        """Report an owned service exit, without automatic restart or camera writes."""
        for role in ('D','C','B'):
            if role in self.owned and not self.system.healthy_child(role):return role
        return None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scene-file',default=SCENE)
    parser.add_argument('--no-browser',action='store_true')
    parser.add_argument('--stop',action='store_true')
    args=parser.parse_args(argv)
    runtime=ROOT/'tools/runtime';runtime.mkdir(parents=True,exist_ok=True)
    pointer=runtime/'live-demo.json'
    if args.stop:
        if not pointer.exists():raise SystemExit('No launcher record found.')
        state=json.loads(pointer.read_text(encoding='utf-8'))
        run=Path(state['run']).resolve();allowed=(ROOT/'reports/live-demo').resolve()
        if run.parent!=allowed or not re.fullmatch('live-[a-f0-9]{12}',run.name):raise SystemExit('Invalid launcher record')
        current=json.loads((run/'state.json').read_text(encoding='utf-8'))
        if current['status']=='STOPPED':print('Already stopped.');return 0
        (run/'stop.request').write_text('stop',encoding='ascii')
        print('Stop requested. Keep controller open; wait for STOPPED before closing.');return 0
    try:
        from .launch_system import WindowsSystem
    except ImportError:
        parser.error('Install requirements-demo.txt and requirements-sftp.txt in the selected project venv.')
    lease=CameraLease(runtime/'live-demo.lock')
    run=ROOT/'reports/live-demo'/('live-'+uuid.uuid4().hex[:12])
    supervisor=Launcher(WindowsSystem(),run,args.scene_file)
    run.mkdir(parents=True)
    pointer.write_text(json.dumps({'run':str(run)}),encoding='utf-8')
    requested=False
    def stop_request(*unused):
        nonlocal requested
        requested=True
    signal.signal(signal.SIGINT,stop_request)
    supervisor.cancelled=lambda:requested or (run/'stop.request').exists()
    try:
        try:
            url=supervisor.start()
        except Exception as error:
            supervisor.state['status']='START_FAILED'
            from .core import AgentFault
            detail=error.reason if isinstance(error,AgentFault) else str(error) if isinstance(error,RuntimeError) else type(error).__name__
            supervisor.event('START_FAILED: '+detail)
            if supervisor.shutdown():return 1
        else:
            if not args.no_browser:
                try:webbrowser.open(url)
                except Exception:supervisor.event('Browser not opened; use Demo URL manually.')
            print('Stop task in webpage first. Ctrl+C or scripts/stop-live-demo.ps1 requests safe shutdown.',flush=True)
        reported_exit=None
        while True:
            exited=supervisor.exited_service()
            if exited and exited!=reported_exit:
                reported_exit=exited
                supervisor.event(exited+' EXITED: no automatic restart; requesting safe shutdown.')
                requested=True
            if requested or (run/'stop.request').exists():
                requested=False;(run/'stop.request').unlink(missing_ok=True)
                if supervisor.shutdown():return 0
            time.sleep(.25)
    finally:
        supervisor.system.close()
        lease.close()


if __name__=='__main__':
    raise SystemExit(main())
