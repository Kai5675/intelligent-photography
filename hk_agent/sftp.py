"""Password-file authentication and task-scoped SFTP capture downloads.

No credential storage, control-channel changes, or global connection manager.
"""

import base64
from copy import deepcopy
import errno
import hashlib
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import time

import paramiko

from .core import AgentFault
from .transfer_files import CaptureFiles, MAX_IMAGE_BYTES


class TransferError(AgentFault):
    def __init__(self, code, *, retryable=False):
        super().__init__(code, code)  # Only controlled codes reach logs or Agent errors.
        self.code, self.retryable = code, retryable


def known_host_paths(value):
    """ssh -G on Windows emits unquoted absolute paths even with user-name spaces."""
    parts = []
    for token in shlex.split(value, posix=False):
        quoted = token.startswith(('"', "'"))
        token = token.strip('"\'')
        boundary = quoted or re.match(r'^(?:[A-Za-z]:[\\/]|[/\\]|~[\\/]|__PROGRAMDATA__|none$)', token)
        if boundary or not parts:
            parts.append(token)
        else:
            parts[-1] += ' '+token
    result = []
    for part in parts:
        if part == 'none':
            continue
        part = part.replace('__PROGRAMDATA__', os.environ.get('PROGRAMDATA', 'C:/ProgramData'))
        path = Path(os.path.expandvars(part)).expanduser()
        if not path.is_absolute():
            raise TransferError('AMBIGUOUS_KNOWN_HOSTS_PATH')
        result.append(path)
    return result


def effective_config(alias="workstation"):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", alias):
        raise TransferError("INVALID_CONFIG")
    result = subprocess.run(['ssh','-G',alias], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=10)
    if result.returncode:
        raise TransferError('SSH_CONFIG_FAILED')
    values = dict(line.split(None, 1) for line in result.stdout.splitlines() if ' ' in line)
    if values.get('stricthostkeychecking') not in ('true', 'yes'):
        raise TransferError('STRICT_HOST_CHECK_REQUIRED')
    if not all(values.get(k) for k in ('hostname','user','port','hostkeyalias')):
        raise TransferError('INCOMPLETE_SSH_CONFIG')
    if any(values.get(k, 'none') != 'none' for k in ('proxycommand','proxyjump')):
        raise TransferError('SSH_PROXY_NOT_SUPPORTED')
    files = []
    for field in ('userknownhostsfile','globalknownhostsfile'):
        files.extend(known_host_paths(values.get(field,'')))
    try:
        port = int(values['port'])
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise TransferError('INVALID_SSH_PORT') from None
    return {'hostname':values['hostname'], 'port':port, 'user':values['user'],
            'host_key_alias':values['hostkeyalias'], 'known_hosts_files':[str(p) for p in files]}


def trusted_keys(config):
    trusted = {}
    for name in config['known_hosts_files']:
        path = Path(name)
        if not path.exists():
            continue
        keys = paramiko.HostKeys()
        keys.load(str(path))  # Read only; never save or auto-add keys.
        for kind, key in (keys.lookup(config['host_key_alias']) or {}).items():
            if kind in trusted and trusted[kind] != key:
                raise TransferError('CONFLICTING_TRUSTED_HOST_KEYS')
            trusted[kind] = key
    if not trusted:
        raise TransferError('TRUSTED_HOST_KEY_MISSING')
    return trusted


def read_password(path):
    if not path.is_file():
        raise TransferError('PASSWORD_FILE_MISSING')
    if not 0 < path.stat().st_size <= 4096:
        raise TransferError('PASSWORD_FILE_INVALID')
    try:
        text = path.read_text(encoding='utf-8-sig').removesuffix('\n').removesuffix('\r')
    except UnicodeError:
        raise TransferError('PASSWORD_FILE_ENCODING') from None
    if not text or any(c in text for c in ('\r','\n','\x00')):
        raise TransferError('PASSWORD_FILE_MUST_BE_ONE_LINE')
    return text  # Preserve legitimate spaces; never print or include in exceptions.


def network_interruption(error):
    """Retry only identifiable transport failures, never arbitrary SSH errors."""
    if isinstance(error, (paramiko.AuthenticationException, FileNotFoundError, PermissionError)):
        return False
    if isinstance(error, (EOFError, ConnectionError, TimeoutError)):
        return True
    if isinstance(error, OSError):
        return error.errno in {errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE,
                               errno.ETIMEDOUT, errno.ENETRESET, errno.ENETUNREACH,
                               errno.EHOSTUNREACH, 10053, 10054, 10060}
    return isinstance(error, paramiko.SSHException) and str(error).startswith('Server connection dropped:')


class SSHSession:
    """Serial, explicitly owned session. A changed configuration latches a stop.

    One reconnect allowance across this session's lifetime, not per image.
    Callers may lend this object to downloaders, retaining close ownership.
    """
    def __init__(self, alias='workstation', password_file=None, max_reconnects=1):
        if type(max_reconnects) is not int or max_reconnects not in (0, 1):
            raise TransferError('INVALID_RECONNECT_LIMIT')
        self.alias = alias
        self.password_file = Path(password_file) if password_file else Path.home()/'.ssh/visionlab.password'
        self.max_reconnects = max_reconnects
        self.sock = self.transport = self.sftp = None
        self.baseline = None
        self.server_key = None
        self.closed = self.config_changed = False
        self.stats = {'ssh_connection_attempts':0, 'ssh_connections_established':0,
            'authentication_attempts':0, 'authentications_succeeded':0, 'sftp_sessions':0,
            'reconnects':0, 'download_attempts':0, 'downloads_completed':0,
            'interactive_password_prompts':0, 'closed_resources':[], 'close_errors':[]}

    def check_configuration(self):
        if self.closed:
            raise TransferError('SFTP_SESSION_CLOSED')
        if self.config_changed:
            raise TransferError('SSH_CONFIG_CHANGED')
        try:
            config = effective_config(self.alias)
        except AgentFault:
            raise
        except Exception:
            raise TransferError('SSH_CONFIG_READ_FAILED') from None
        if self.baseline is None:
            self.baseline = deepcopy(config)
        elif config != self.baseline:
            self.config_changed = True
            self._disconnect()
            raise TransferError('SSH_CONFIG_CHANGED')
        return config

    def connect(self):
        config = self.check_configuration()  # Always read ssh -G on a new connection.
        if self.sftp is not None:
            if not self.transport.is_active() or not self.transport.is_authenticated():
                raise TransferError('SSH_NETWORK_INTERRUPTED', retryable=True)
            return self
        try:
            keys = trusted_keys(config)
            if not self.password_file.is_file():
                raise TransferError('PASSWORD_FILE_MISSING')
            self.stats['ssh_connection_attempts'] += 1
            self.sock = socket.create_connection((config['hostname'], config['port']), timeout=15)
            self.stats['ssh_connections_established'] += 1
            self.transport = paramiko.Transport(self.sock)
            self.transport.banner_timeout = 15
            self.transport.auth_timeout = 20
            self.transport.channel_timeout = 30
            options = self.transport.get_security_options()
            options.key_types = tuple(k for k in options.key_types if k in keys or
                                      (k.startswith('rsa-sha2-') and 'ssh-rsa' in keys))
            self.transport.start_client(timeout=20)
            actual = self.transport.get_remote_server_key()
            if actual.get_name() not in keys or actual != keys[actual.get_name()] or (
                    self.server_key is not None and actual != self.server_key):
                raise TransferError('HOST_KEY_MISMATCH')
            self.server_key = actual
            self.stats['host_key_verified_before_authentication'] = True
            self.stats['host_key_fingerprint'] = 'SHA256:'+base64.b64encode(
                hashlib.sha256(actual.asbytes()).digest()).decode().rstrip('=')
            password = read_password(self.password_file)
            try:
                self.stats['authentication_attempts'] += 1
                self.transport.auth_password(config['user'], password, fallback=False)
            finally:
                password = None
            if not self.transport.is_authenticated():
                raise TransferError('AUTHENTICATION_FAILED')
            self.stats['authentications_succeeded'] += 1
            self.transport.set_keepalive(30)
            self.sftp = paramiko.SFTPClient.from_transport(self.transport)
            self.stats['sftp_sessions'] += 1
            self.sftp.get_channel().settimeout(30)
            self.stats['connection'] = deepcopy(config)
            return self
        except AgentFault:
            self._disconnect()
            raise
        except paramiko.AuthenticationException:
            self._disconnect()
            raise TransferError('AUTHENTICATION_FAILED') from None
        except Exception as error:
            retryable = network_interruption(error)
            self._disconnect()
            raise TransferError('SSH_NETWORK_INTERRUPTED' if retryable else 'SSH_CONNECTION_FAILED',
                                retryable=retryable) from None

    def reconnect(self):
        if self.stats['reconnects'] >= self.max_reconnects:
            raise TransferError('SFTP_RECONNECT_EXHAUSTED')
        self._disconnect()
        self.check_configuration()  # Config changes must never cross to a new endpoint.
        self.stats['reconnects'] += 1
        return self.connect()  # Reload trust and password file; no cached password.

    def _disconnect(self):
        for name in ('sftp','transport','sock'):
            resource = getattr(self, name)
            if resource is not None:
                try:
                    resource.close()
                    self.stats['closed_resources'].append('socket' if name == 'sock' else name)
                except Exception:
                    self.stats['close_errors'].append(name)
                finally:
                    setattr(self, name, None)

    def close(self):
        self._disconnect()
        self.closed = True

    def __enter__(self):
        return self.connect()

    def __exit__(self, *args):
        self.close()


class SFTPImages(CaptureFiles):
    """Capture-scoped file acceptance over an owned or explicitly borrowed session."""
    def __init__(self, directory, remote_directory, size=(512,512), alias='workstation',
                 timeout=120, max_reconnects=1, session=None):
        super().__init__(directory, remote_directory, size)
        if not isinstance(timeout,(int,float)) or isinstance(timeout,bool) or not 0 < timeout <= 600:
            raise TransferError('INVALID_TRANSFER_TIMEOUT')
        self.session = session if session is not None else SSHSession(alias, max_reconnects=max_reconnects)
        self.owns_session, self.timeout, self.closed = session is None, timeout, False

    @property
    def stats(self):
        return deepcopy(self.session.stats)

    def check_configuration(self):
        if self.closed:
            raise TransferError('SFTP_DOWNLOADER_CLOSED')
        return self.session.check_configuration()

    def connect(self):
        self.check_configuration()
        self.session.connect()
        return self

    def download(self, remote, capture_id, *, expected_sha256=None):
        path, destination, temporary = self.paths(remote, capture_id)
        if expected_sha256 is not None and not re.fullmatch(r'[0-9a-f]{64}',expected_sha256):
            raise TransferError('INVALID_REFERENCE_HASH')
        self.check_configuration()
        started = time.monotonic()
        completed = False
        try:
            while True:
                try:
                    self.session.connect()
                    self.session.stats['download_attempts'] += 1
                    sftp = self.session.sftp
                    sftp.get_channel().settimeout(min(30,self.timeout))
                    if not 0 < sftp.stat(path.as_posix()).st_size <= MAX_IMAGE_BYTES:
                        raise TransferError('INVALID_IMAGE')
                    def progress(done,total):
                        if total > MAX_IMAGE_BYTES or done > MAX_IMAGE_BYTES:
                            raise TransferError('INVALID_IMAGE')
                        if time.monotonic()-started > self.timeout:
                            raise TransferError('TRANSFER_TIMEOUT')
                    sftp.get(path.as_posix(),str(temporary),callback=progress,prefetch=False)
                    if time.monotonic()-started > self.timeout:
                        raise TransferError('TRANSFER_TIMEOUT')
                    self.check_configuration()
                    metadata = self.commit(temporary,destination,expected_sha256)
                    self.session.stats['downloads_completed'] += 1
                    completed = True
                    return {**metadata, 'protocol':'sftp',
                            'seconds':round(time.monotonic()-started,4),
                            'historical_hash_match':True if expected_sha256 else None}
                except Exception as error:
                    retryable = getattr(error,'retryable',False) or network_interruption(error)
                    if not retryable:
                        if isinstance(error,AgentFault):
                            raise
                        code = 'REMOTE_FILE_MISSING' if isinstance(error,FileNotFoundError) else (
                            'REMOTE_PERMISSION_DENIED' if isinstance(error,PermissionError) else 'SFTP_DOWNLOAD_FAILED')
                        raise TransferError(code) from None
                    if temporary.exists():
                        temporary.unlink()
                    if time.monotonic()-started >= self.timeout:
                        raise TransferError('TRANSFER_TIMEOUT') from None
                    self.session.reconnect()  # At most once, same remote file, no camera operation.
        finally:
            if temporary.exists():
                temporary.unlink()
            if not completed:
                self.session._disconnect()

    def close(self):
        if self.owns_session:
            self.session.close()
        self.closed = True

    def __enter__(self):
        return self.connect()

    def __exit__(self,*args):
        self.close()


