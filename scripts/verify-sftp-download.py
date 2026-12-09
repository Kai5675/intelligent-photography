"""7.1.1B transfer-only acceptance; no camera commands and no rendering.

Local preflight by default. --run makes at most one SSH connection and downloads
exactly two existing historical frames through the production transfer factory.
"""

import argparse
import json
from pathlib import Path, PureWindowsPath
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hk_agent.live import make_image_transfer
from hk_agent.sftp import TransferError, effective_config, trusted_keys
from hk_agent.transfer_files import png_metadata

HISTORY = ROOT/'test-results/vlm-live-dc-20261208/D/events.jsonl'


def historical_images():
    images = []
    for line in HISTORY.read_text(encoding='utf-8').splitlines():
        event = json.loads(line)
        if event['event'] != 'capture_downloaded':
            continue
        capture = event['capture']
        remote = PureWindowsPath(capture['remote_path'])
        parent = PureWindowsPath('D:/Virtual_flat/hk/tests') / capture['run_id']
        if remote.parent != parent or remote.name != capture['capture_id']+'.png' or '..' in remote.parts:
            raise TransferError('UNSAFE_HISTORICAL_PATH')
        reference = HISTORY.parent/'downloads'/remote.name
        info = png_metadata(reference)
        if info['sha256'] != capture['transfer']['sha256']:
            raise TransferError('HISTORICAL_REFERENCE_HASH_MISMATCH')
        images.append({'remote':remote.as_posix(), 'reference':str(reference), **info})
        if len(images) == 2:
            return images
    raise TransferError('TWO_HISTORICAL_IMAGES_REQUIRED')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    output = (args.output or ROOT/'test-results'/('sftp-integration-'+uuid.uuid4().hex[:12])).resolve()
    if args.run:
        output.mkdir(parents=True, exist_ok=False)
    report = {'stage':'7.1.1B', 'status':'PREFLIGHT', 'downloads':[],
              'api_calls':0, 'blender_actions':0, 'new_renders':0,
              'ssh_connection_attempts':0, 'authentication_attempts':0,
              'acceptance_scope':'Production image transfer factory only; not a photography loop'}
    downloader = None
    started = time.monotonic()
    try:
        config = effective_config()
        report['connection'] = config
        trusted_keys(config)
        if not (Path.home()/'.ssh/visionlab.password').is_file():
            raise TransferError('PASSWORD_FILE_MISSING')
        images = historical_images()
        if args.run:
            # This is the same constructor factory and download contract used by CLI/LiveExecutor.
            # Real acceptance allows one connection only, so disable the production retry allowance.
            downloader = make_image_transfer('sftp', output, str(PureWindowsPath(images[0]['remote']).parent),
                                             max_reconnects=0)
            for item in images:
                capture_id = PureWindowsPath(item['remote']).stem
                result = downloader.download(item['remote'],capture_id,expected_sha256=item['sha256'])
                if result['bytes'] != item['bytes']:
                    raise TransferError('HISTORICAL_SIZE_MISMATCH')
                report['downloads'].append(result)
            report['status'] = 'PASS'
        else:
            report.update(status='PREFLIGHT_ONLY_NO_NETWORK',planned_images=images)
    except Exception as error:
        report.update(status='STOPPED',error_code=getattr(error,'reason',type(error).__name__))
    finally:
        if downloader is not None:
            downloader.close()
            report.update(downloader.stats)
            report['resources_closed'] = downloader.session.closed and not any(
                (downloader.session.sock,downloader.session.transport,downloader.session.sftp))
            if report['close_errors'] or not report['resources_closed']:
                report.update(status='STOPPED',error_code='RESOURCE_CLOSE_FAILED')
    report['seconds'] = round(time.monotonic()-started,4)
    if args.run:
        (output/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report['status'] in ('PASS','PREFLIGHT_ONLY_NO_NETWORK') else 1


if __name__ == '__main__':
    raise SystemExit(main())
