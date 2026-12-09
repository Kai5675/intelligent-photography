"""Start the original LMH HTTP bridge with an explicit, local lifecycle."""

import importlib.util
import os
import sys
from pathlib import Path


def main():
    sys.dont_write_bytecode = True
    source = Path(__file__).resolve().parent.parent / 'lmh' / 'transport' / 'blender_mcp_bridge.py'
    spec = importlib.util.spec_from_file_location('hk_lmh_http_bridge', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class ExclusiveBridge(module.ThreadingHTTPServer):
        allow_reuse_address = False

    if module.HTTP_HOST != '127.0.0.1':
        raise RuntimeError('Expected a loopback-only HTTP bridge.')
    with ExclusiveBridge((module.HTTP_HOST, module.HTTP_PORT), module.BridgeHandler) as server:
        print(f'LMH_HTTP_READY pid={os.getpid()} endpoint=http://{module.HTTP_HOST}:{module.HTTP_PORT}/mcp upstream={module.BACKEND}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    # Do not call shutdown() from the same serve_forever thread.
    print('LMH HTTP bridge stopped.', flush=True)


if __name__ == '__main__':
    main()
