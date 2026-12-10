"""Supervisor offline acceptance: no actual SSH, process launches, API or renders."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from hk_agent.adapters import ROOT
from hk_agent.launch import Launcher, PROJECT_ID, SCENE, verify_remote
from hk_agent.demo_service import DemoController


def audit():
    return {'schema':'hk-live-audit-v1','scene_exists':True,'cpu_percent':8,'free_memory_mib':8192,
            'gpu_free_mib':[4096],'backend_matches':True,'launcher_matches':True,
            'listeners':[{'pid':55,'address':'127.0.0.1'}],
            'blender_processes':[{'pid':55,'hk':True,'owned':True,'scene_matches':True,'started':'remote-birth'}]}


class Clock:
    def __init__(self):self.value=0
    def now(self):return self.value
    def sleep(self,seconds):self.value+=seconds


class FakeSystem:
    def __init__(self):
        self.owner='unit-user';self.config={'hostname':'unit.invalid','port':10022}
        self.data=audit();self.rows={};self.info={};self.children={};self.killed=[]
        self.spawns=[];self.reads=[];self.error=None;self.closed=False;self.busy=False
        self.accepting=True;self.changed=False;self.token=None;self.reused_demo=None

    def local(self):
        if self.error in ('MISSING_API_KEY','PASSWORD_FILE_MISSING','HOST_KEY_MISMATCH'):raise RuntimeError(self.error)
        return deepcopy(self.config)
    def remote(self,scene):return deepcopy(self.data)
    def check_config(self,expected):
        if self.changed:raise RuntimeError('SSH_CONFIG_CHANGED')
    def listeners(self):return deepcopy(self.rows)
    def process(self,pid):return deepcopy(self.info.get(pid))
    def tunnel_matches(self,pid,config):return not self.changed
    def healthy_child(self,role):return role in self.children
    def owned_pid(self,role,pid):return self.children.get(role)==pid
    def close(self):self.closed=True
    def add(self,role,pid,port):
        args={'B':['ssh.exe','-N','-o','StrictHostKeyChecking=yes','-L','127.0.0.1:13855:127.0.0.1:13854','workstation'],
              'C':['python.exe',str(ROOT/'scripts/start-lmh-bridge.py')],
              'D':['python.exe','-m','hk_agent.demo']}[role]
        self.info[pid]={'pid':pid,'started':'birth-'+str(pid),'owner':self.owner,'exe':args[0],'args':args}
        self.rows[port]={'pid':pid,'port':port,'address':'127.0.0.1'}
    def spawn(self,role,run,scene=None,port=None,token=None):
        self.spawns.append(role);pid=100+len(self.spawns);self.children[role]=pid
        if role=='A':
            (run/'remote-blender-start-test.txt').write_text('HK_LMH_READY pid=55',encoding='utf-8')
            self.data=audit()
        else:
            self.add(role,pid,{'B':13855,'C':9877}.get(role,port))
            if role=='D':self.token=token
            if self.error==role+'_FAIL':self.rows.pop({'B':13855,'C':9877}.get(role,port))
        return {'pid':pid,'started':'birth-'+str(pid)}
    def camera_check(self,run):
        if self.error=='CAMERA_FAIL':raise RuntimeError('WRONG_REMOTE_SCENE')
        self.reads+=['get_scene_info','get_camera_pose']
        return {'location':[7,-10,7],'rotation':[1.1,0,.58]}
    def http(self,port,path='/hk-demo/status',token=None):
        if self.error=='HTTP_FAIL':raise TimeoutError()
        row=self.rows.get(port)
        if not row or port<7860:raise ConnectionError()
        if path.endswith('drain'):
            if token!=self.token:raise PermissionError()
            self.accepting=False
        return {'kind':'hk-photography-demo-v1','pid':row['pid'],'project_id':PROJECT_ID,'live':True,
                'api_budget':5,'action_cap':4,'iterations':4,'accepting_tasks':self.accepting,'busy':self.busy}
    def kill(self,role):
        self.killed.append(role);pid=self.children.pop(role,None)
        self.rows={port:row for port,row in self.rows.items() if row['pid']!=pid}


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.run=Path(self.temp.name)/'live-test';self.run.mkdir()
        self.clock=Clock();self.system=FakeSystem()
        self.launcher=Launcher(self.system,self.run,timeout=2,shutdown_timeout=2,
            clock=self.clock.now,sleep=self.clock.sleep,emit=lambda *a:None)
        guard=patch.object(socket,'socket',side_effect=AssertionError('No real network'))
        guard.start();self.addCleanup(guard.stop)

    def test_normal_reuses_remote_and_stops_only_own_local_chain_in_reverse(self):
        self.assertEqual(self.launcher.start(),'http://127.0.0.1:7860')
        self.assertEqual(self.system.spawns,['B','C','D'])
        self.assertEqual(self.system.reads,['get_scene_info','get_camera_pose'])
        self.assertFalse(self.launcher.state['remote']['created'])
        self.assertTrue(self.launcher.shutdown())
        self.assertEqual(self.system.killed,['D','C','B'])
        self.assertNotIn(self.system.token,(self.run/'state.json').read_text())

    def test_remote_start_is_recorded_but_never_stopped(self):
        self.system.data['listeners']=[];self.system.data['blender_processes']=[]
        self.launcher.start();self.assertTrue(self.launcher.state['remote']['created'])
        self.assertEqual(self.system.spawns,['A','B','C','D'])
        self.launcher.shutdown();self.assertNotIn('A',self.system.killed)

    def test_existing_local_services_are_validated_and_preserved(self):
        for role,pid,port in (('B',10,13855),('C',11,9877),('D',12,7860)):self.system.add(role,pid,port)
        self.launcher.start();self.assertEqual(self.system.spawns,[])
        self.launcher.shutdown();self.assertEqual(self.system.killed,[])

    def test_foreign_tunnel_port_is_not_reused_or_killed(self):
        self.system.add('B',10,13855);self.system.info[10]['args']=['other.exe']
        with self.assertRaisesRegex(RuntimeError,'CONFLICT'):self.launcher.start()
        self.launcher.shutdown();self.assertEqual(self.system.killed,[])

    def test_foreign_bridge_port_cleans_only_new_tunnel(self):
        self.system.add('C',10,9877);self.system.info[10]['owner']='other-user'
        with self.assertRaisesRegex(RuntimeError,'CONFLICT'):self.launcher.start()
        self.launcher.shutdown();self.assertEqual(self.system.killed,['B'])

    def test_unrelated_web_service_selects_next_port(self):
        self.system.add('D',10,7860);self.system.info[10]['args']=['unrelated.py']
        self.assertEqual(self.launcher.start(),'http://127.0.0.1:7861')

    def test_port_changes_use_current_config_not_old_hardcoded_port(self):
        self.system.config['port']=45678
        self.launcher.start();self.assertEqual(self.launcher.config['port'],45678)
        self.system.changed=True
        with self.assertRaisesRegex(RuntimeError,'CONFIG_CHANGED'):self.system.check_config(self.launcher.config)

    def test_missing_key_password_or_host_trust_fails_before_spawning(self):
        for error in ('MISSING_API_KEY','PASSWORD_FILE_MISSING','HOST_KEY_MISMATCH'):
            self.system.error=error
            with self.subTest(error=error),self.assertRaisesRegex(RuntimeError,error):self.launcher.start()
        self.assertEqual(self.system.spawns,[])

    def test_unverified_remote_owner_scene_hash_or_public_bind_is_refused(self):
        variants=[]
        for key in ('owned','scene_matches'):
            x=audit();x['blender_processes'][0][key]=False;variants.append(x)
        for key in ('backend_matches','launcher_matches'):
            x=audit();x[key]=False;variants.append(x)
        x=audit();x['listeners'][0]['address']='0.0.0.0';variants.append(x)
        for data in variants:
            with self.subTest(data=data),self.assertRaises(RuntimeError):verify_remote(data)

    def test_resource_shortage_and_unready_existing_hk_refuse_new_instance(self):
        for key,value in (('free_memory_mib',500),('cpu_percent',99),('gpu_free_mib',[])):
            x=audit();x[key]=value
            with self.subTest(key=key),self.assertRaises(RuntimeError):verify_remote(x)
        x=audit();x['listeners']=[]
        with self.assertRaisesRegex(RuntimeError,'NOT_READY'):verify_remote(x)

    def test_bridge_failure_timeout_cleans_partial_owned_services(self):
        self.system.error='C_FAIL'
        with self.assertRaisesRegex(RuntimeError,'TIMEOUT'):self.launcher.start()
        self.assertTrue(self.launcher.shutdown())
        self.assertEqual(self.system.killed,['C','B'])

    def test_camera_read_failure_never_starts_demo(self):
        self.system.error='CAMERA_FAIL'
        with self.assertRaisesRegex(RuntimeError,'SCENE'):self.launcher.start()
        self.launcher.shutdown();self.assertEqual(self.system.spawns,['B','C'])

    def test_busy_stop_does_not_cut_control_chain_then_can_retry(self):
        self.launcher.start();self.system.busy=True
        self.assertFalse(self.launcher.shutdown());self.assertEqual(self.system.killed,[])
        self.assertFalse(self.system.accepting)
        self.system.busy=False
        self.assertTrue(self.launcher.shutdown());self.assertEqual(self.system.killed,['D','C','B'])

    def test_unknown_demo_state_preserves_every_dependency(self):
        self.launcher.start();self.system.error='HTTP_FAIL'
        self.assertFalse(self.launcher.shutdown());self.assertEqual(self.system.killed,[])

    def test_unexpected_demo_exit_preserves_control_chain(self):
        self.launcher.start();self.system.children.pop('D')
        self.assertEqual(self.launcher.exited_service(),'D')
        self.assertFalse(self.launcher.shutdown())
        self.assertEqual(self.system.killed,[])

    def test_cleanup_identity_failure_preserves_remaining_dependencies(self):
        self.launcher.start()
        with patch.object(self.system,'kill',side_effect=RuntimeError('PROCESS_IDENTITY_CHANGED')):
            self.assertFalse(self.launcher.shutdown())
        self.assertEqual(self.system.killed,[])
        self.assertEqual(self.launcher.state['status'],'STOP_DEFERRED')

    def test_existing_busy_demo_refuses_even_readonly_remote_startup(self):
        self.system.add('D',12,7860);self.system.busy=True
        with self.assertRaisesRegex(RuntimeError,'BUSY'):self.launcher.start()
        self.assertEqual(self.system.spawns,[])

    def test_cancellation_blocks_next_service_creation(self):
        self.launcher.cancelled=lambda:True
        with self.assertRaisesRegex(RuntimeError,'CANCELLED'):self.launcher.start()
        self.assertEqual(self.system.spawns,[])

    def test_local_launcher_lock_rejects_duplicate_without_services(self):
        from hk_agent.demo_live import CameraLease
        path=self.run/'launcher.lock';first=CameraLease(path)
        try:
            with self.assertRaises(Exception):CameraLease(path)
        finally:first.close()


class LifecycleTests(unittest.TestCase):
    def test_drain_stops_admission_and_waits_for_original_task_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            controller=DemoController(Path(directory))
            job=controller.start('one',delay=.5)
            controller.begin_shutdown()
            with self.assertRaisesRegex(Exception,'关闭'):controller.start('two')
            self.assertTrue(job.done.wait(15))
            self.assertFalse(controller.lifecycle_status()['busy'])
            self.assertFalse(controller.lifecycle_status()['accepting_tasks'])

    @unittest.skipUnless(importlib.util.find_spec('gradio'),'Optional Demo dependency')
    def test_local_control_endpoint_requires_token_and_has_no_credentials(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hk_agent.demo import install_lifecycle
        with tempfile.TemporaryDirectory() as directory:
            controller=DemoController(Path(directory));app=FastAPI()
            install_lifecycle(app,controller,'unit-test-control')
            with TestClient(app) as client:
                status=client.get('/hk-demo/status').json()
                self.assertNotIn('unit-test-control',str(status))
                self.assertEqual(client.post('/hk-demo/drain').status_code,403)
                self.assertTrue(controller.accepting_tasks)
                response=client.post('/hk-demo/drain',headers={'X-HK-Control':'unit-test-control'})
                self.assertEqual(response.status_code,200)
                self.assertFalse(response.json()['accepting_tasks'])

    @unittest.skipUnless(importlib.util.find_spec('paramiko'),'Optional SFTP dependency')
    def test_pid_reuse_prevents_native_process_termination(self):
        from hk_agent.launch_system import WindowsSystem
        system=WindowsSystem();system.owner='unit-user'
        original={'pid':999,'started':'old','owner':'unit-user','args':['python','owned-script']}
        system.children['C']=(MagicMock(),original)
        with patch.object(system,'process',return_value={**original,'started':'new'}),patch('subprocess.run') as native:
            with self.assertRaisesRegex(RuntimeError,'IDENTITY_CHANGED'):system.kill('C')
            native.assert_not_called()


if __name__=='__main__':unittest.main()
