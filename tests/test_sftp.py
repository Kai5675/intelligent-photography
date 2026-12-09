"""Production SFTP tests; all connections and passwords are local fakes."""

import importlib.util
from contextlib import contextmanager
from copy import deepcopy
import io
import json
from pathlib import Path
import runpy
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image
from hk_agent.core import AgentFault

ROOT = Path(__file__).resolve().parent.parent
HAS_PARAMIKO = importlib.util.find_spec('paramiko') is not None


@unittest.skipUnless(HAS_PARAMIKO, 'Optional dependency: requirements-sftp.txt in .venv-demo')
class SFTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from hk_agent import sftp
        cls.module = sftp
        cls.verify = runpy.run_path(str(ROOT/'scripts/verify-sftp-download.py'))
        cls.ns = sftp.__dict__
        cls.key = cls.module.paramiko.RSAKey.generate(1024)
        cls.other_key = cls.module.paramiko.RSAKey.generate(1024)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.password = self.output/'password'
        self.password.write_text('unit-test-placeholder\n', encoding='utf-8')
        self.config = {'hostname':'unit-test.invalid','port':12345,'user':'test-user',
                       'host_key_alias':'fixed-identity','known_hosts_files':[]}
        self.images = self.verify['historical_images']()
        self.sock = MagicMock()
        self.transport = MagicMock()
        self.transport.get_security_options.return_value.key_types = ('ssh-ed25519','rsa-sha2-512')
        self.transport.get_remote_server_key.return_value = self.key
        self.transport.is_authenticated.return_value = True
        self.sftp = MagicMock()
        by_path = {i['remote']:i for i in self.images}
        self.sftp.stat.side_effect = lambda path:SimpleNamespace(st_size=by_path[path]['bytes'])
        def get(remote, local, callback, prefetch):
            data = Path(by_path[remote]['reference']).read_bytes()
            Path(local).write_bytes(data)
            callback(len(data),len(data))
        self.sftp.get.side_effect = get
        self.report = {k:0 for k in ('ssh_connection_attempts','ssh_connections_established',
            'authentication_attempts','authentications_succeeded','sftp_sessions','download_attempts')}
        self.report.update(downloads=[],closed_resources=[],close_errors=[],host_key_verified_before_authentication=False)
        self.guard = patch.object(socket, 'socket', side_effect=AssertionError('No real networking in tests'))
        self.guard.start()
        self.addCleanup(self.guard.stop)

    def execute(self):
        with patch.object(self.module.socket,'create_connection',return_value=self.sock) as connect, \
             patch.object(self.module.paramiko,'Transport',return_value=self.transport), \
             patch.object(self.module.paramiko.SFTPClient,'from_transport',return_value=self.sftp), \
             patch.object(self.module,'effective_config',return_value=self.config), \
             patch.object(self.module,'trusted_keys',return_value={'ssh-rsa':self.key}):
            session = self.module.SSHSession(password_file=self.password)
            self.report = session.stats
            self.report['downloads'] = []
            downloader = self.module.SFTPImages(self.output, str(Path(self.images[0]['remote']).parent), session=session)
            try:
                for item in self.images:
                    self.report['downloads'].append(downloader.download(
                        item['remote'],Path(item['remote']).stem,expected_sha256=item['sha256']))
            finally:
                session.close()
        return connect

    def test_one_connection_one_password_auth_two_downloads(self):
        def authenticate(user,password,fallback):
            self.assertTrue(self.report['host_key_verified_before_authentication'])
            self.assertEqual(password, 'unit-test-placeholder')
            self.assertFalse(fallback)
        self.transport.auth_password.side_effect = authenticate
        connect = self.execute()
        connect.assert_called_once_with(('unit-test.invalid',12345),timeout=15)
        self.transport.auth_password.assert_called_once()
        self.assertEqual(self.sftp.get.call_count,2)
        self.assertEqual(self.report['sftp_sessions'],1)
        self.assertEqual(self.report['authentications_succeeded'],1)
        self.assertTrue(all(d['historical_hash_match'] for d in self.report['downloads']))
        self.assertEqual(self.report['closed_resources'], ['sftp','transport','socket'])
        self.transport.set_keepalive.assert_called_once_with(30)

    def test_mismatch_never_reads_password_or_authenticates(self):
        self.transport.get_remote_server_key.return_value = self.other_key
        with patch.dict(self.ns, {'read_password':MagicMock(side_effect=AssertionError('No password read'))}):
            with self.assertRaises(self.module.TransferError) as error:
                self.execute()
        self.assertEqual(error.exception.code,'HOST_KEY_MISMATCH')
        self.transport.auth_password.assert_not_called()
        self.assertEqual(self.report['authentication_attempts'],0)
        self.transport.close.assert_called_once()
        self.sock.close.assert_called_once()

    def test_authentication_failure_is_not_retried(self):
        self.transport.auth_password.side_effect = self.module.paramiko.AuthenticationException('test failure')
        with self.assertRaisesRegex(self.module.TransferError,"AUTHENTICATION_FAILED"):
            self.execute()
        self.assertEqual(self.report['authentication_attempts'],1)
        self.sftp.get.assert_not_called()
        self.transport.close.assert_called_once()

    def test_missing_password_file_no_auth(self):
        self.password.unlink()
        with self.assertRaises(self.module.TransferError) as error:
            self.execute()
        self.assertEqual(error.exception.code,'PASSWORD_FILE_MISSING')
        self.transport.auth_password.assert_not_called()

    def test_remote_missing_stops_without_second_download(self):
        self.sftp.stat.side_effect = FileNotFoundError()
        with self.assertRaisesRegex(self.module.TransferError,"REMOTE_FILE_MISSING"):
            self.execute()
        self.sftp.stat.assert_called_once()
        self.sftp.get.assert_not_called()
        self.sftp.close.assert_called_once()

    def test_corrupt_image_removed_not_accepted(self):
        self.sftp.get.side_effect = lambda remote,local,**kw:Path(local).write_bytes(b'not PNG')
        with self.assertRaises(Exception):
            self.execute()
        self.assertFalse(list(self.output.glob('*.part')))
        self.assertEqual(self.report['downloads'],[])
        self.assertEqual(self.sftp.get.call_count,1)

    def test_valid_png_wrong_historical_hash_is_rejected(self):
        def get(remote,local,**kw):
            Image.new('RGB',(512,512),'white').save(local,format='PNG')
        self.sftp.get.side_effect = get
        with self.assertRaises(AgentFault) as error:
            self.execute()
        self.assertEqual(error.exception.reason,'IMAGE_HASH_MISMATCH')
        self.assertFalse(list(self.output.glob('*.part')))

    def test_password_format_bom_crlf_and_spaces(self):
        self.password.write_bytes(b'\xef\xbb\xbf unit-test-placeholder \r\n')
        self.assertEqual(self.module.read_password(self.password),' unit-test-placeholder ')
        for bad in ('','one\ntwo','one\n\n'):
            self.password.write_text(bad,encoding='utf-8')
            with self.assertRaises(self.module.TransferError):
                self.module.read_password(self.password)

    def test_effective_config_uses_ssh_g_and_current_port(self):
        output = ('hostname unit-test.invalid\nuser test-user\nport 23456\n'
                  'hostkeyalias fixed-identity\nstricthostkeychecking true\n'
                  'userknownhostsfile C:\\Users\\Test User/.ssh/known_hosts C:\\Users\\Test User/.ssh/known_hosts2\n')
        with patch.object(self.module.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=output)) as run:
            config = self.module.effective_config()
        self.assertEqual(run.call_args.args[0],['ssh','-G','workstation'])
        self.assertEqual(config['port'],23456)
        self.assertEqual(len(config['known_hosts_files']),2)
        self.assertIn('Test User',config['known_hosts_files'][0])

    def test_alias_lookup_is_readonly_and_missing_key_fails(self):
        path = self.output/'known_hosts'
        hashed = self.module.paramiko.HostKeys.hash_host('fixed-identity')
        path.write_text(hashed+' ssh-rsa '+self.key.get_base64()+'\n',encoding='utf-8')
        original = path.read_bytes()
        self.config['known_hosts_files']=[str(path)]
        self.assertEqual(self.module.trusted_keys(self.config)['ssh-rsa'],self.key)
        self.assertEqual(path.read_bytes(),original)
        self.config['host_key_alias']='unknown-identity'
        with self.assertRaises(self.module.TransferError) as error:
            self.module.trusted_keys(self.config)
        self.assertEqual(error.exception.code,'TRUSTED_HOST_KEY_MISSING')

    def test_main_does_not_log_arbitrary_exception_or_password(self):
        fake_secret = 'unit-test-do-not-record'
        output = self.output/'new-run'
        with patch.dict(self.verify['main'].__globals__, {'effective_config':MagicMock(side_effect=RuntimeError(fake_secret))}), \
             patch('sys.stdout',new_callable=io.StringIO) as stdout:
            result = self.verify['main'](['--run','--output',str(output)])
        record=(output/'verification.json').read_text(encoding='utf-8')
        self.assertNotIn(fake_secret,stdout.getvalue()+record)
        self.assertEqual(result,1)
        self.assertEqual(json.loads(record)['ssh_connection_attempts'],0)

    @contextmanager
    def adapters(self, max_reconnects=1):
        self.second_transport = MagicMock()
        self.second_transport.get_security_options.return_value.key_types = ('rsa-sha2-512',)
        self.second_transport.get_remote_server_key.return_value = self.key
        self.second_transport.is_authenticated.return_value = True
        self.second_sftp = MagicMock()
        self.second_sftp.stat.side_effect = self.sftp.stat.side_effect
        self.second_sftp.get.side_effect = self.sftp.get.side_effect
        with patch.object(self.module.socket,'create_connection',return_value=self.sock) as connect, \
             patch.object(self.module.paramiko,'Transport',side_effect=[self.transport,self.second_transport]), \
             patch.object(self.module.paramiko.SFTPClient,'from_transport',side_effect=[self.sftp,self.second_sftp]), \
             patch.object(self.module,'effective_config',side_effect=lambda alias='workstation':deepcopy(self.config)), \
             patch.object(self.module,'trusted_keys',return_value={'ssh-rsa':self.key}):
            session = self.module.SSHSession(password_file=self.password,max_reconnects=max_reconnects)
            downloader = self.module.SFTPImages(self.output/'formal',str(Path(self.images[0]['remote']).parent),session=session)
            try:
                yield downloader, session, connect
            finally:
                session.close()

    def first(self, downloader, index=0):
        item=self.images[index]
        return downloader.download(item['remote'],Path(item['remote']).stem,expected_sha256=item['sha256'])

    def test_network_drop_reconnects_once_same_file_and_reloads_password(self):
        with self.adapters() as (downloader,session,connect):
            def drop(remote,local,**kw):
                Path(local).write_bytes(b'partial')
                self.password.write_text('updated-unit-test-placeholder',encoding='utf-8')
                raise ConnectionResetError()
            self.sftp.get.side_effect=drop
            result=self.first(downloader)
            self.assertTrue(result['historical_hash_match'])
            self.assertEqual(session.stats['ssh_connection_attempts'],2)
            self.assertEqual(session.stats['reconnects'],1)
            self.assertEqual(self.sftp.get.call_args.args[0],self.second_sftp.get.call_args.args[0])
            self.second_transport.auth_password.assert_called_once_with('test-user','updated-unit-test-placeholder',fallback=False)
            self.assertFalse(list((self.output/'formal').glob('*.part')))

    def test_reconnect_budget_is_for_session_not_every_image(self):
        with self.adapters() as (downloader,session,connect):
            self.sftp.get.side_effect=EOFError()
            self.first(downloader)
            self.second_sftp.get.side_effect=EOFError()
            with self.assertRaisesRegex(AgentFault,'RECONNECT_EXHAUSTED'):self.first(downloader,1)
            self.assertEqual(connect.call_count,2)
            self.assertEqual(session.stats['reconnects'],1)

    def test_real_acceptance_disables_reconnect(self):
        with self.adapters(max_reconnects=0) as (downloader,session,connect):
            self.sftp.get.side_effect=ConnectionResetError()
            with self.assertRaisesRegex(AgentFault,'RECONNECT_EXHAUSTED'):self.first(downloader)
            self.assertEqual(connect.call_count,1)

    def test_config_change_on_reconnect_does_not_contact_new_port(self):
        with self.adapters() as (downloader,session,connect):
            def drop(*args,**kw):
                self.config['port']+=1
                raise EOFError()
            self.sftp.get.side_effect=drop
            with self.assertRaisesRegex(AgentFault,'SSH_CONFIG_CHANGED'):self.first(downloader)
            self.assertEqual(connect.call_count,1)
            self.assertTrue(session.config_changed)

    def test_config_change_between_images_latches_stop(self):
        with self.adapters() as (downloader,session,connect):
            self.first(downloader)
            self.config['hostname']='other.invalid'
            with self.assertRaisesRegex(AgentFault,'SSH_CONFIG_CHANGED'):self.first(downloader,1)
            self.config['hostname']='unit-test.invalid'
            with self.assertRaisesRegex(AgentFault,'SSH_CONFIG_CHANGED'):downloader.check_configuration()
            self.assertEqual(connect.call_count,1)

    def test_new_session_uses_updated_port(self):
        with self.adapters() as (downloader,session,connect):
            self.first(downloader);session.close();self.config['port']=34567
            other=self.module.SSHSession(password_file=self.password)
            try:
                next_downloader=self.module.SFTPImages(self.output/'next',str(Path(self.images[0]['remote']).parent),session=other)
                self.first(next_downloader,1)
                self.assertEqual(connect.call_args.args[0],('unit-test.invalid',34567))
            finally:other.close()

    def test_borrowed_session_owner_closes_it(self):
        with self.adapters() as (downloader,session,connect):
            self.first(downloader);downloader.close()
            self.transport.close.assert_not_called()
            other=self.module.SFTPImages(self.output/'next',str(Path(self.images[0]['remote']).parent),session=session)
            self.first(other,1)
            self.assertEqual(connect.call_count,1)
        self.transport.close.assert_called_once()

    def test_owned_downloader_close_is_idempotent(self):
        with self.adapters() as (downloader,session,connect):
            own=self.module.SFTPImages(self.output/'owned',str(Path(self.images[0]['remote']).parent))
            own.session.password_file=self.password
            self.first(own);own.close();own.close()
            self.transport.close.assert_called_once()
            with self.assertRaisesRegex(AgentFault,'CLOSED'):self.first(own,1)

    def test_path_hash_and_duplicate_refused_before_transfer(self):
        with self.adapters() as (downloader,session,connect):
            for remote,capture in [('D:/private/a.png','x'),(str(downloader.remote)+'/../x.png','x'),(self.images[0]['remote'],'../x')]:
                with self.assertRaises(AgentFault):downloader.download(remote,capture)
            with self.assertRaisesRegex(AgentFault,'REFERENCE_HASH'):
                downloader.download(self.images[0]['remote'],'valid',expected_sha256='invalid')
            self.assertEqual(connect.call_count,0)
            self.first(downloader)
            with self.assertRaisesRegex(AgentFault,'overwrite'):self.first(downloader)
            self.assertEqual(session.stats['download_attempts'],1)

    def test_wrong_size_and_permission_error_not_retried(self):
        with self.adapters() as (downloader,session,connect):
            self.sftp.get.side_effect=lambda remote,local,**kw:Image.new('RGB',(32,32)).save(local,format='PNG')
            with self.assertRaisesRegex(AgentFault,'Unexpected'):self.first(downloader)
            self.assertEqual(session.stats['reconnects'],0)

    def test_permission_error_not_retried(self):
        with self.adapters() as (downloader,session,connect):
            self.sftp.stat.side_effect=PermissionError()
            with self.assertRaisesRegex(AgentFault,'REMOTE_PERMISSION_DENIED'):self.first(downloader)
            self.assertEqual(connect.call_count,1)
            self.assertEqual(session.stats['reconnects'],0)

    def test_cleanup_attempts_all_resources_if_one_close_fails(self):
        with self.adapters() as (downloader,session,connect):
            self.first(downloader)
            self.sftp.close.side_effect=OSError('unit test close failure')
            session.close()
            self.transport.close.assert_called_once()
            self.sock.close.assert_called_once()
            self.assertEqual(session.stats['close_errors'],['sftp'])
            self.assertTrue(session.closed)

    def test_factory_and_cli_selection_keep_scp_default(self):
        from hk_agent.__main__ import main
        from hk_agent.live import SCPImages
        config=json.loads((ROOT/'configs/rehearsal.json').read_text(encoding='utf-8'))
        config['live']['transfer']='sftp'
        file=self.output/'task.json';file.write_text(json.dumps(config),encoding='utf-8')
        for flags,expected in [([],SCPImages),(['--transfer','sftp'],self.module.SFTPImages),(['--transfer','scp'],SCPImages),
                               (['--config',str(file)],self.module.SFTPImages),
                               (['--config',str(file),'--transfer','scp'],SCPImages)]:
            found=[]
            def constructor(*args,**kwargs):
                found.append(kwargs['transfer_factory'](str(Path(self.images[0]['remote']).parent)))
                raise RuntimeError('approved factory reached without camera calls')
            with patch('hk_agent.live.LiveExecutor',side_effect=constructor):
                with self.assertRaisesRegex(RuntimeError,'approved factory'):
                    main(['--mode','rehearsal','--allow-remote',*flags])
            self.assertIsInstance(found[0],expected)
            if hasattr(found[0],'close'):found[0].close()

    def test_auth_failure_during_transfer_never_falls_back_to_scp(self):
        with self.adapters() as (downloader,session,connect), \
             patch('hk_agent.live.SCPImages.download',side_effect=AssertionError('No automatic SCP fallback')):
            self.sftp.get.side_effect=self.module.paramiko.AuthenticationException('unit test')
            with self.assertRaises(AgentFault):self.first(downloader)
            self.assertEqual(connect.call_count,1)
            self.assertEqual(session.stats['reconnects'],0)

    def test_timeout_is_enforced_by_progress_and_partial_is_removed(self):
        with self.adapters() as (downloader,session,connect):
            def delayed(remote,local,callback,**kwargs):
                Path(local).write_bytes(b'partial')
                with patch.object(self.module.time,'monotonic',return_value=10**12):
                    callback(7,self.images[0]['bytes'])
            self.sftp.get.side_effect=delayed
            with self.assertRaisesRegex(AgentFault,'TRANSFER_TIMEOUT'):self.first(downloader)
            self.assertEqual(session.stats['reconnects'],0)
            self.assertFalse(list((self.output/'formal').iterdir()))

    def test_cli_closes_executor_when_task_raises(self):
        from hk_agent.__main__ import main
        config=json.loads((ROOT/'configs/hk-fixture/scenes/hk_color_geometry/scene.json').read_text(encoding='utf-8'))
        executor=MagicMock();executor.scene=config
        agent=MagicMock();agent.state={'stop_reason':None,'iterations':0,'best':None}
        agent.run.side_effect=RuntimeError('unit test task error')
        agent.stop.side_effect=lambda reason,error:agent.state.update(stop_reason=reason)
        with patch('hk_agent.live.LiveExecutor',return_value=executor), \
             patch('hk_agent.__main__.Agent',return_value=agent),patch('sys.stdout',new_callable=io.StringIO):
            code=main(['--mode','rehearsal','--allow-remote','--transfer','sftp','--output',str(self.output/'cli')])
        self.assertEqual(code,1)
        executor.close.assert_called_once()
        agent.persist.assert_called_once()


if __name__ == '__main__':
    unittest.main()
