# -*- coding: utf-8 -*-
"""
Blender MCP 桥（纯 POST 转发版，零第三方依赖）

链路：
    WorkBuddy --streamable-http--> 本桥 :9877/mcp
        --HTTP POST JSON-RPC--> 本机 127.0.0.1:13855/mcp
        --SSH 隧道--> 学长机器 127.0.0.1:13854  (blender_mcp_tcp.py)

关键：后端 blender_mcp_tcp.py 是单线程 HTTP 服务，GET /mcp 是死循环 SSE 流，
会把服务线程占死。所以本桥只用 POST（绝不开 GET），后端 POST 直接返回 JSON-RPC。

安全：桥本身不执行任何操作；只有 WorkBuddy 明确调用工具时才转发一条 JSON-RPC。
"""
import http.server
import json
import socketserver
import sys
import urllib.error
import urllib.request

BACKEND = "http://127.0.0.1:13855/mcp"
HTTP_HOST = "127.0.0.1"
HTTP_PORT = 9877
TIMEOUT = 180


def post_backend(payload_bytes):
    req = urllib.request.Request(
        BACKEND,
        data=payload_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read()


class BridgeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _reply(self, data, status=200, ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length else b""
        try:
            upstream = post_backend(body)
            if not upstream:
                self._reply(
                    json.dumps({
                        "jsonrpc": "2.0", "id": None,
                        "error": {"code": -32000, "message": "empty response from backend"},
                    }).encode("utf-8")
                )
                return
            self._reply(upstream)
        except urllib.error.HTTPError as exc:
            self._reply(exc.read() or b"{}", status=exc.code)
        except Exception as exc:
            self._reply(
                json.dumps({
                    "jsonrpc": "2.0", "id": None,
                    "error": {"code": -32000, "message": f"bridge error: {exc}"},
                }).encode("utf-8")
            )

    def do_GET(self):
        self._reply(b"{}", status=405, ctype="application/json")

    def do_DELETE(self):
        self._reply(b"", status=202, ctype="application/json")

    def log_message(self, fmt, *args):
        sys.stderr.write("[bridge] " + (fmt % args) + "\n")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    server = ThreadingHTTPServer((HTTP_HOST, HTTP_PORT), BridgeHandler)
    print(f"[bridge] WorkBuddy MCP endpoint: http://{HTTP_HOST}:{HTTP_PORT}/mcp", flush=True)
    print(f"[bridge] forwarding POST -> {BACKEND}", flush=True)
    print("[bridge] ready. Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[bridge] stopped.", flush=True)
        server.shutdown()


if __name__ == "__main__":
    main()
