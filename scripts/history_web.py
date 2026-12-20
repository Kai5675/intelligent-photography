"""Loopback history browser. Static index.html also works directly from disk."""
from functools import lru_cache
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from pathlib import Path
import sys
from urllib.parse import urlsplit
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hk_agent import photo_movie as movies


@lru_cache(maxsize=8)
def plan(key):
    return movies.history_plan(movies.history_record(key))


class HistoryHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(movies.HISTORY), **kwargs)

    def list_directory(self, path):
        self.send_error(404)

    def video(self, start=False):
        key = urlsplit(self.path).path.removeprefix('/video/').split('/')[0]
        try:
            recipe = plan(key)
            note, movie = movies.status(recipe)
            if start:
                note = movies.generate(recipe)
            if movie and self.path.endswith('/file'):
                return self.send_movie(movie)
            data = dict(note=note if movie or movies.available() else '未配置本机Blender，仍可浏览全部照片。',
                        enabled=movies.available() and not movie and not note.startswith('生成中'),
                        busy=note.startswith('生成中'), file=f'/video/{key}/file' if movie else None)
        except (ValueError, KeyError, OSError, StopIteration, SystemExit, RuntimeError) as e:
            data = dict(enabled=False,note=str(e) if isinstance(e,ValueError) else '场景包或轨迹资料不完整。')
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_movie(self, path):
        size = path.stat().st_size
        start, end = 0, size-1
        requested = self.headers.get('Range')
        if requested:
            match = re.fullmatch(r'bytes=(\d+)-(\d*)', requested)
            if not match or int(match[1]) >= size:
                return self.send_error(416)
            start = int(match[1])
            end = min(end,int(match[2])) if match[2] else end
            if end < start:
                return self.send_error(416)
        self.send_response(206 if requested else 200)
        self.send_header('Accept-Ranges','bytes')
        self.send_header('Content-Type','video/mp4')
        self.send_header('Content-Length',str(end-start+1))
        if requested:
            self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.end_headers()
        with path.open('rb') as f:
            f.seek(start)
            left = end-start+1
            while left:
                block = f.read(min(left,65536))
                if not block:
                    break
                self.wfile.write(block)
                left -= len(block)

    def do_GET(self):
        if self.path == '/media/Waterspeed-AB-orbit.mp4' and movies.BUNDLED.is_file():
            return self.send_movie(movies.BUNDLED)
        if self.path.startswith('/video/'):
            return self.video()
        super().do_GET()

    def do_POST(self):
        origin = f'http://127.0.0.1:{self.server.server_port}'
        if (self.headers.get('Origin') != origin or self.headers.get('Host') != origin[7:]
                or self.headers.get('X-Photo-Movie') != 'generate' or not self.path.startswith('/video/')):
            return self.send_error(403)
        self.video(start=True)


if __name__ == '__main__':
    with ThreadingHTTPServer(('127.0.0.1',0), HistoryHandler) as http:
        url = f'http://127.0.0.1:{http.server_port}/index.html'
        print('HISTORY_READY',url,flush=True)
        if '--no-browser' not in sys.argv:
            webbrowser.open(url)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
