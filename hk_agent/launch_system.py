"""Windows process/SSH adapters for the small Live Demo supervisor."""
import ast
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.request

from .adapters import ROOT, LMHTools
from .demo_live import check_model_configuration
from .sftp import SSHSession, effective_config, trusted_keys, read_password
from .live import configured_live_executor


def ps_json(code, timeout=15):
    import base64
    prefix="$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
    encoded=base64.b64encode((prefix+code).encode('utf-16-le')).decode()
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-EncodedCommand',encoded],
                          capture_output=True,timeout=timeout,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError('LOCAL_PROCESS_INSPECTION_FAILED; inspect manually in PowerShell')
    return json.loads(result.stdout.decode('utf-8-sig'))


def windows_args(command):
    count=ctypes.c_int()
    parse=ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes=[ctypes.c_wchar_p,ctypes.POINTER(ctypes.c_int)]
    parse.restype=ctypes.POINTER(ctypes.c_wchar_p)
    pointer=parse(command,ctypes.byref(count))
    if not pointer:
        return []
    try:return [pointer[i] for i in range(count.value)]
    finally:
        free=ctypes.windll.kernel32.LocalFree
        free.argtypes=[ctypes.c_void_p];free(pointer)


class WindowsSystem:
    def __init__(self):
        self.session=None
        self.children={}
        self.owner=None

    def local(self):
        if os.name!='nt':raise RuntimeError('Windows PowerShell is required')
        os.environ['GRADIO_ANALYTICS_ENABLED']='False'
        for module in ('gradio','paramiko','cv2','PIL'):
            __import__(module)
        check_model_configuration()
        config=effective_config('workstation')
        trusted_keys(config)
        value=read_password(Path.home()/'.ssh/visionlab.password');value=None
        self.owner=ps_json('[System.Security.Principal.WindowsIdentity]::GetCurrent().Name | ConvertTo-Json -Compress')
        return config

    def check_config(self, expected):
        if effective_config('workstation')!=expected:
            raise RuntimeError('SSH_CONFIG_CHANGED; stop and reconfirm the photography chain')

    def remote(self, scene):
        if self.session is None:
            self.session=SSHSession('workstation',max_reconnects=0)
            self.session.connect()
        self.session.check_configuration()
        source=ROOT/'scripts/blender-lmh-service.py'
        tree=ast.parse(source.read_text(encoding='utf-8'))
        backend=next(n.value.value for n in tree.body if isinstance(n,ast.Assign)
                     and any(isinstance(t,ast.Name) and t.id=='EXPECTED_SHA256' for t in n.targets))
        result=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',
            str(ROOT/'scripts/run-mcp-audit.ps1'),'-LiveDemo','-EmitPayload','-SceneFile',scene,
            '-ExpectedBackendHash',backend,'-ExpectedLauncherHash',hashlib.sha256(source.read_bytes()).hexdigest()],
            capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:raise RuntimeError('AUDIT_PAYLOAD_FAILED')
        payload=json.loads(result.stdout.decode('utf-8-sig'))
        channel=self.session.transport.open_session(timeout=10)
        try:
            channel.settimeout(10)
            channel.exec_command('powershell.exe -NoLogo -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand '+payload['encoded_command'])
            channel.sendall((payload['payload']+'\n').encode())
            channel.shutdown_write()
            chunks=[];deadline=time.monotonic()+40
            while time.monotonic()<deadline:
                if channel.recv_ready():chunks.append(channel.recv(65536))
                if channel.recv_stderr_ready():channel.recv_stderr(65536)  # Never log arbitrary remote error text.
                if channel.exit_status_ready() and not channel.recv_ready():break
                time.sleep(.05)
            else:raise RuntimeError('REMOTE_AUDIT_TIMEOUT')
            if channel.recv_exit_status()!=0:raise RuntimeError('REMOTE_AUDIT_FAILED; use run-mcp-audit.ps1 -Stage53 manually')
            text=b''.join(chunks).decode('utf-8-sig',errors='replace')
            for line in text.splitlines():
                if line.startswith('HK_LIVE_AUDIT_JSON='):return json.loads(line.split('=',1)[1])
            raise RuntimeError('REMOTE_AUDIT_RESULT_MISSING')
        finally:channel.close()

    def process(self, pid):
        value=ps_json("$p=Get-CimInstance Win32_Process -Filter 'ProcessId=%d';if(-not $p){'null'}else{$o=Invoke-CimMethod -InputObject $p -MethodName GetOwner;@{pid=$p.ProcessId;parent=$p.ParentProcessId;started=$p.CreationDate.ToUniversalTime().ToString('o');exe=$p.ExecutablePath;command=$p.CommandLine;owner=($o.Domain+'\\'+$o.User)}|ConvertTo-Json -Compress}" % int(pid))
        if value:value['args']=windows_args(value.pop('command') or '')
        return value

    def listeners(self):
        from .launch import WEB_FIRST as first, WEB_LAST as last
        rows=ps_json("ConvertTo-Json -Compress -InputObject @((Get-NetTCPConnection -State Listen | Where-Object {$_.LocalPort -in @(13855,9877) -or ($_.LocalPort -ge %d -and $_.LocalPort -le %d)})|ForEach-Object {@{port=$_.LocalPort;address=$_.LocalAddress;pid=$_.OwningProcess}})" % (first,last))
        if isinstance(rows,dict):rows=[rows]
        grouped={}
        for row in rows or []:
            if row['port'] in grouped and grouped[row['port']]['pid']!=row['pid']:
                raise RuntimeError('MULTIPLE_LOCAL_PORT_OWNERS')
            grouped[row['port']]=row
        return grouped

    def tunnel_matches(self, pid, config):
        import socket
        connections=ps_json("ConvertTo-Json -Compress -InputObject @((Get-NetTCPConnection -OwningProcess %d -State Established -ErrorAction SilentlyContinue)|ForEach-Object {@{address=$_.RemoteAddress;port=$_.RemotePort}})" % int(pid))
        if isinstance(connections,dict):connections=[connections]
        addresses={x[4][0] for x in socket.getaddrinfo(config['hostname'],config['port'])}
        return any(c['port']==config['port'] and c['address'] in addresses for c in connections or [])

    def spawn(self, role, run, scene=None, port=None, token=None):
        script=ROOT/'scripts'
        if role=='A':
            args=['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(script/'start-remote-blender.ps1'),'-Service','lmh','-SceneFile',scene,'-LogDirectory',str(run)]
        elif role=='B':
            args=['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(script/'start-blender-tunnel.ps1'),'-LocalPort','13855','-RemotePort','13854']
        elif role=='C':args=[os.sys.executable,'-u','-B','-X','utf8',str(script/'start-lmh-bridge.py')]
        else:
            args=[os.sys.executable,'-u','-B','-X','utf8','-m','hk_agent.demo','--managed-lifecycle','--port',str(port),
                  '--allow-api','--allow-remote','--allow-live-vlm','--api-budget','5','--live-action-cap','4','--max-iterations','4',
                  '--config',str(ROOT/'configs/rehearsal.json')]
        env=dict(os.environ)
        if token:env['HK_DEMO_CONTROL_TOKEN']=token
        log=None
        flags=subprocess.CREATE_NEW_PROCESS_GROUP
        if role in ('A','B'):flags|=subprocess.CREATE_NEW_CONSOLE
        else:
            flags|=subprocess.CREATE_NO_WINDOW
            log=(run/(role+'.log')).open('ab')
        try:
            child=subprocess.Popen(args,cwd=ROOT,env=env,stdout=log,stderr=log,creationflags=flags)
        finally:
            if log:log.close()
        info=self.process(child.pid)
        if not info:raise RuntimeError(role+'_PROCESS_EXITED; inspect '+str(run))
        self.children[role]=(child,info)
        return {k:info[k] for k in ('pid','started')}

    def healthy_child(self, role):
        return role in self.children and self.children[role][0].poll() is None

    def owned_pid(self, role, pid):
        root=self.children[role][1]
        current=self.process(pid)
        for _ in range(8):
            if not current:return False
            if current['pid']==root['pid']:return current['started']==root['started'] and current['owner']==self.owner
            current=self.process(current['parent'])
        return False

    def kill(self, role):
        child,original=self.children[role]
        current=self.process(original['pid'])
        if not current:return
        if (current['started'],current['owner'],current['args'])!=(original['started'],self.owner,original['args']):
            raise RuntimeError('PROCESS_IDENTITY_CHANGED; refusing to stop '+role)
        # Only the verified parent and its own children, never an image-name kill.
        result=subprocess.run(['taskkill.exe','/PID',str(current['pid']),'/T','/F'],capture_output=True,timeout=15,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode and child.poll() is None:raise RuntimeError('PROCESS_STOP_FAILED: '+role)
        child.wait(timeout=15)

    def http(self, port, path='/hk-demo/status', token=None):
        headers={'X-HK-Control':token} if token else {}
        req=urllib.request.Request('http://127.0.0.1:'+str(port)+path,headers=headers,
                                   data=b'' if token else None,method='POST' if token else 'GET')
        with urllib.request.urlopen(req,timeout=3) as response:return json.load(response)

    def camera_check(self, run):
        config=json.loads((ROOT/'configs/rehearsal.json').read_text(encoding='utf-8'))
        executor=configured_live_executor(LMHTools(),config,run,transfer='sftp')
        import uuid
        executor.bind_task('hk-'+uuid.uuid4().hex[:12],config['case_id'])
        try:
            # Read-only operations only; never observe/reset/preview/step/render.
            executor.ensure_scene()
            return executor.read_pose()
        finally:executor.close()

    def close(self):
        if self.session:self.session.close()
