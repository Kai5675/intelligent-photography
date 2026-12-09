"""Proposed LMH service launcher; deploy only after explicit user approval.

Reuses the reviewed remote LMH handler without editing it. HTTP requests run
on Blender's main thread, listening exclusively on the IPv4 loopback address.
This file does not create scenes, change cameras, save projects or render.
"""

import hashlib
import importlib.util
import os
import sys
from http.server import HTTPServer
from pathlib import Path

import bpy

SOURCE = Path(r'D:\Virtual_flat\lmh\mcp_blender\blender_mcp_tcp.py')
EXPECTED_SHA256 = '1838913c8ddb84c37c249596448c4246474025f4a68343423cf47176fe3ec113'
HOST, PORT = '127.0.0.1', 13854


def main():
    if not bpy.app.background:
        raise RuntimeError('Use an independent background Blender instance.')
    if hashlib.sha256(SOURCE.read_bytes()).hexdigest() != EXPECTED_SHA256:
        raise RuntimeError('LMH source changed since review; stop for review.')
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('hk_lmh_backend', SOURCE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    class ExclusiveHTTPServer(HTTPServer):
        allow_reuse_address = False

    with ExclusiveHTTPServer((HOST, PORT), module.Handler) as server:
        print(f'HK_LMH_READY pid={os.getpid()} address={HOST}:{PORT} tools={len(module.tools)}', flush=True)
        print(f'LMH source reused read-only: {SOURCE}', flush=True)
        # The delivered Handler's bpy calls execute on this main thread.
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
