"""Project-local headless adapter; the teammate's addon file stays unchanged.

Run with Blender --background --factory-startup --disable-autoexec --python.
Blender data access stays on this process's main thread. No UI classes are
registered, model endpoints called, scenes loaded, files saved or renders run.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import socket
import sys
from pathlib import Path

import bpy

ADDON = Path(r'C:\Users\admin\AppData\Roaming\Blender Foundation\Blender\5.2\scripts\addons\blender_mcp.py')
EXPECTED_SHA256 = '71d2a68f607b6d5092c2fbe921a9f31730b144c7c4acf71775740656502335b6'
HOST, PORT = '127.0.0.1', 9876
MAX_COMMAND_BYTES = 8 * 1024 * 1024


def main():
    if not bpy.app.background:
        raise RuntimeError('Use a dedicated background Blender process.')
    if hashlib.sha256(ADDON.read_bytes()).hexdigest() != EXPECTED_SHA256:
        raise RuntimeError('Existing addon changed since review; stop and inspect it again.')
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('hk_existing_blender_addon', ADDON)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    class HeadlessBackend(module.BlenderMCPServer):
        def execute_code(self, code):
            # The old addon executes code but discards printed query results.
            # Add the result field expected by mcp-for-blender 2.3.1, in memory.
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = super().execute_code(code)
            return {**result, 'result': output.getvalue()}

    backend = HeadlessBackend(host=HOST, port=PORT)
    decoder = json.JSONDecoder()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((HOST, PORT))
        listener.listen(1)
        print(f'HK_BRIDGE_READY Blender={bpy.app.version_string} address={HOST}:{PORT}', flush=True)
        print('Existing addon reused without registration or disk changes. No get_addon_info protocol version is claimed.', flush=True)
        while True:
            client, _ = listener.accept()
            with client:
                buffer = b''
                while True:
                    try:
                        chunk = client.recv(8192)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buffer += chunk
                    if len(buffer) > MAX_COMMAND_BYTES:
                        break
                    try:
                        text = buffer.decode('utf-8')
                    except UnicodeDecodeError:
                        continue
                    try:
                        command, end = decoder.raw_decode(text.lstrip())
                    except json.JSONDecodeError:
                        continue
                    if text.lstrip()[end:].strip():
                        break  # This protocol uses one in-flight request per client.
                    buffer = b''
                    if not isinstance(command, dict):
                        break
                    try:
                        response = backend.execute_command(command)
                    except Exception as error:
                        response = {'status': 'error', 'message': str(error)}
                    try:
                        client.sendall(json.dumps(response, ensure_ascii=False).encode('utf-8'))
                    except OSError:
                        break


if __name__ == '__main__':
    main()
