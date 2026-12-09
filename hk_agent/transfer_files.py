"""Shared capture paths and PNG acceptance for SCP and SFTP."""

import hashlib
from pathlib import Path, PureWindowsPath
import re
import uuid

from .core import AgentFault

MAX_IMAGE_BYTES = 16 * 1024 * 1024


def png_metadata(path, size=(512, 512)):
    from PIL import Image
    path = Path(path)
    if not path.exists() or not 0 < path.stat().st_size <= MAX_IMAGE_BYTES:
        raise AgentFault('INVALID_IMAGE', 'Missing, empty or oversized PNG')
    with Image.open(path) as image:
        if image.format != 'PNG' or image.size != tuple(size):
            raise AgentFault('INVALID_IMAGE', 'Unexpected render format or dimensions')
        image.verify()
    with Image.open(path) as image:
        image.load()
    return {'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'bytes':path.stat().st_size, 'size':list(size)}


class CaptureFiles:
    def __init__(self, directory, remote_directory, size=(512, 512)):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.remote = PureWindowsPath(remote_directory)
        allowed = PureWindowsPath('D:/Virtual_flat/hk/tests')
        if '..' in self.remote.parts or not self.remote.is_relative_to(allowed) or self.remote == allowed:
            raise AgentFault('INVALID_CONFIG', 'Require a dedicated directory under HK tests')
        self.size = tuple(size)

    def paths(self, remote, capture_id):
        path = PureWindowsPath(remote)
        if path.parent != self.remote or '..' in path.parts or not re.fullmatch(r'[A-Za-z0-9_.-]+\.png', path.name):
            raise AgentFault('UNSAFE_REMOTE_PATH', 'Only this run\'s explicitly named PNG files may be downloaded')
        if not re.fullmatch(r'[A-Za-z0-9_-]+', capture_id):
            raise AgentFault('INVALID_CAPTURE', 'Invalid capture identifier')
        destination = self.directory/(capture_id+'.png')
        if destination.exists():
            raise AgentFault('IMAGE_EXISTS', 'Refusing to overwrite a capture')
        temporary = self.directory/(capture_id+'-'+uuid.uuid4().hex+'.part')
        return path, destination, temporary

    def commit(self, temporary, destination, expected_sha256=None):
        info = png_metadata(temporary, self.size)
        if expected_sha256 is not None and info['sha256'] != expected_sha256:
            raise AgentFault('IMAGE_HASH_MISMATCH', 'Image differs from the trusted reference')
        if destination.exists():
            raise AgentFault('IMAGE_EXISTS', 'Refusing to overwrite a capture')
        temporary.rename(destination)
        return {'path':str(destination.resolve()), **info}
