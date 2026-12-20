#!/usr/bin/env python3
"""带 Range 的极简 HTTP 文件服务，用来给 Switch 端 agent 做「边下边装」测试。

    python3 http_range_server.py --port 8899 \
        --file /vivitter.nsp=/Volumes/data/nsp/game7/sxs-vivitter_for_nintendo_switch.nsp \
        --file /suika.nsp="/Volumes/data/nsp/game6/Suika Game Planet [0100D3D02477A000][v0][BASE].nsp"
    # 也可以直接给个目录，按相对路径取：
    python3 http_range_server.py --root /Volumes/data/nsp

为什么不用 `python3 -m http.server`：它不支持 Range，而 Switch 那边的数据源
是按 offset 随机读的（先探测 NSP 头、后面按 chunk 顺序拉）。没有 Range 就只能
从头顺序吐，装不了。

每个请求打一行日志（偏移 + 字节数），方便和卡上 agent 的 log.txt 对齐时间线。
"""

import argparse
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

FILES = {}      # URL 路径 -> 本地绝对路径
ROOT = None
LOCK = threading.Lock()

RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def resolve(path: str):
    if path in FILES:
        return FILES[path]
    if ROOT and path.startswith("/"):
        cand = os.path.join(ROOT, path.lstrip("/"))
        if os.path.isfile(cand):
            return cand
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TseedRange/1.0"

    def log_message(self, fmt, *args):     # 关掉默认日志，用自己的
        pass

    def _log(self, status, start, length, total):
        with LOCK:
            sys.stderr.write(
                f"{self.command} {self.path} -> {status} bytes={start}-{start + length - 1}/{total}\n")
            sys.stderr.flush()

    def _resolve_size(self):
        local = resolve(unquote(self.path.split("?")[0]))
        if not local:
            return None, 0
        return local, os.path.getsize(local)

    def do_HEAD(self):
        local, size = self._resolve_size()
        if not local:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            self._log(404, 0, 0, 0)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self._log(200, 0, 0, size)

    def do_GET(self):
        local, size = self._resolve_size()
        if not local:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            self._log(404, 0, 0, 0)
            return

        rng = self.headers.get("Range")
        start, end = 0, size - 1
        partial = False
        if rng:
            m = RANGE_RE.match(rng.strip())
            if m:
                if m.group(1) == "" and m.group(2):
                    start = max(0, size - int(m.group(2)))
                elif m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(size - 1, int(m.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                self._log(416, start, 0, size)
                return
            partial = True

        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        self._log(206 if partial else 200, start, length, size)

        sent = 0
        try:
            with open(local, "rb") as f:
                f.seek(start)
                while sent < length:
                    chunk = f.read(min(262144, length - sent))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass       # 客户端主动断开（比如它只要前 4KB 探测头部）


def main():
    global ROOT
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--root", default=None)
    ap.add_argument("--file", action="append", default=[],
                    help="URL路径=本地文件，可重复")
    args = ap.parse_args()

    ROOT = args.root
    for spec in args.file:
        url_path, _, local = spec.partition("=")
        if not os.path.isfile(local):
            sys.exit(f"not found: {local}")
        FILES[url_path if url_path.startswith("/") else "/" + url_path] = os.path.abspath(local)

    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    srv.daemon_threads = True
    for p, local in FILES.items():
        print(f"http://0.0.0.0:{args.port}{p}  ->  {local} ({os.path.getsize(local)} B)")
    if ROOT:
        print(f"root: {ROOT}")
    print("serving...", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
