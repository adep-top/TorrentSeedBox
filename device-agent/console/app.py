#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tseed 控制台 —— 集中管理多台 Switch，把 NSP 推送到指定机器并自动安装。

零依赖：只用 Python 标准库。启动后浏览器打开 http://<本机>:8088

工作方式：
  * 控制台自带一个支持 Range 的静态文件服务（复用 tools/http_range_server.py），
    把游戏库目录暴露给 Switch；
  * 每台 Switch 上跑着 tseed sysmodule（TCP 8099）。控制台发一条
    `PUSH <url> <remote>`，Switch 自己下载 + 安装 + 出图标；
  * 下载/安装进度靠 `PING` 的 `dl=<done>/<total> dst=<0..3>` 实时刷新；
  * 安装完成后默认删掉 Switch 上的临时 nsp，避免占满 SD。
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
DEFAULT_LIB = os.path.join(HERE, "library")
DEVICES_FILE = os.path.join(HERE, "devices.json")

PORT = 8099
LOCK = threading.Lock()
DEV_STAT = {}   # ip -> 最近一次成功的状态快照
DEVICES = {}          # ip -> {"name": str}
JOBS = {}             # id -> dict
JOB_SEQ = [0]
EVENTS = []           # 最近事件
LIB_CACHE = {"t": 0, "files": []}

CFG = {
    "library": DEFAULT_LIB,
    "content_port": 8899,
    "public_host": "192.168.2.1",
    "keep_file": False,
}

# ---------------------------------------------------------------- 基础工具


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    with LOCK:
        EVENTS.append(line)
        del EVENTS[:-400]


def save_devices():
    with LOCK:
        data = dict(DEVICES)
    try:
        with open(DEVICES_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError as e:
        log("devices.json 写入失败: %s" % e)


def load_devices():
    global DEVICES
    if os.path.exists(DEVICES_FILE):
        try:
            with open(DEVICES_FILE, encoding="utf-8") as f:
                DEVICES = json.load(f)
        except (OSError, ValueError):
            DEVICES = {}


def talk(ip, cmd, timeout=15.0, port=PORT):
    """发一条命令，读到对端关闭为止，返回文本（失败返回 None）。"""
    try:
        s = socket.create_connection((ip, port), timeout=timeout)
    except OSError:
        return None
    try:
        s.settimeout(timeout)
        s.sendall(cmd.encode() + b"\n")
        buf = b""
        while True:
            try:
                d = s.recv(8192)
            except socket.timeout:
                break
            if not d:
                break
            buf += d
            if len(buf) > 65536:
                break
        return buf.decode("utf-8", "replace").strip()
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def kv(line):
    out = {}
    if not line:
        return out
    for tok in line.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            out[k] = v
    return out


def ping(ip, timeout=6.0, tries=3):
    # sysmodule 的 accept 偶发丢一次连接（errno=113 那类抖动），单发容易误判离线
    txt = None
    for i in range(tries):
        txt = talk(ip, "PING", timeout=timeout)
        if txt and txt.startswith("PONG"):
            break
        time.sleep(1.0)
    if not txt or not txt.startswith("PONG"):
        return None
    d = kv(txt)
    dl = d.get("dl", "0/0")
    done, _, total = dl.partition("/")
    try:
        d["dl_done"] = int(done)
        d["dl_total"] = int(total)
    except ValueError:
        d["dl_done"] = d["dl_total"] = 0
    d["raw"] = txt
    return d


def info(ip, timeout=6.0):
    txt = talk(ip, "INFO", timeout=timeout)
    if not txt or not txt.startswith("INFO"):
        # INFO 会在安装时被队列挡住，退回 PING 的判断
        return None
    d = kv(txt)
    for k in ("sd_total", "sd_free", "up_s"):
        try:
            d[k] = int(d.get(k, 0))
        except ValueError:
            d[k] = 0
    return d


# ---------------------------------------------------------------- 游戏库


def scan_library(force=False):
    now = time.time()
    with LOCK:
        if not force and LIB_CACHE["files"] and now - LIB_CACHE["t"] < 20:
            return LIB_CACHE["files"]
    root = CFG["library"]
    files = []
    if os.path.isdir(root):
        for dirpath, _dirs, names in os.walk(root):
            for n in names:
                if not n.lower().endswith((".nsp", ".xci")):
                    continue
                full = os.path.join(dirpath, n)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    continue
                rel = os.path.relpath(full, root)
                files.append({
                    "name": n,
                    "rel": rel,
                    "size": size,
                    "url": "http://%s:%d/%s" % (CFG["public_host"], CFG["content_port"],
                                                quote(rel)),
                })
    files.sort(key=lambda x: x["name"].lower())
    with LOCK:
        LIB_CACHE["files"] = files
        LIB_CACHE["t"] = now
    return files


def ensure_content_server():
    """起一个支持 Range 的静态服务，把游戏库暴露给 Switch。"""
    script = os.path.join(REPO, "tools", "http_range_server.py")
    if not os.path.exists(script):
        log("找不到 %s，跳过内容服务" % script)
        return None
    port = CFG["content_port"]
    # 已经在监听就不重复起
    probe = socket.socket()
    try:
        probe.settimeout(0.5)
        probe.connect(("127.0.0.1", port))
        probe.close()
        log("内容服务已在 %d 端口运行" % port)
        return None
    except OSError:
        probe.close()
    cmd = [sys.executable, script, "--port", str(port), "--root", CFG["library"]]
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    log("内容服务已启动：%s（root=%s）" % (port, CFG["library"]))
    return p


# ---------------------------------------------------------------- 任务


def new_job(ip, url, remote, name):
    with LOCK:
        JOB_SEQ[0] += 1
        jid = JOB_SEQ[0]
        JOB = {
            "id": jid, "ip": ip, "url": url, "remote": remote, "name": name,
            "state": "queued", "done": 0, "total": 0, "result": "",
            "t0": time.time(), "t1": 0, "msg": "",
        }
        JOBS[jid] = JOB
    return JOB


def monitor(JOB):
    """边下边看进度：PING 里的 dl/dst 就是模块的真实状态。

    上一次任务留下的 dl 值会一直躺在 PING 里，所以先记下基线，
    只有数字变了（或者模块明确处于下载中 dst=1）才更新进度条。
    """
    base = JOB.get("_base") or (0, 0)
    while JOB["state"] in ("queued", "running"):
        p = ping(JOB["ip"], timeout=5.0)
        if p:
            cur = (p.get("dl_done", 0), p.get("dl_total", 0))
            with LOCK:
                JOB["dst"] = p.get("dst", "0")
                if cur != base or p.get("dst") == "1":
                    JOB["done"], JOB["total"] = cur
        time.sleep(3.0)


def remote_size(ip, path):
    """LS 返回 'F push.nsp 1234'，拿最后一列的数字。"""
    txt = talk(ip, "LS %s" % path, timeout=15) or ""
    for line in txt.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "F" and parts[-1].isdigit():
            return int(parts[-1])
    return 0


def run_job(JOB):
    ip, url, remote = JOB["ip"], JOB["url"], JOB["remote"]
    # 设备可能正息屏/刚掉 Wi-Fi：先挂着等它回来，而不是直接失败
    deadline = time.time() + CFG.get("wait_device_s", 1800)
    while not ping(ip, timeout=2.5, tries=1):
        with LOCK:
            JOB["state"] = "waiting"
            JOB["msg"] = "等待设备上线"
        if time.time() > deadline:
            with LOCK:
                JOB["state"] = "fail"
                JOB["result"] = "设备一直没上线"
                JOB["t1"] = time.time()
            log("[%s] 等不到设备上线，放弃 %s" % (ip, JOB["name"]))
            return
        time.sleep(8)

    # 临时文件里可能躺着上一个游戏：尺寸对不上就先删掉，否则续传会 416
    want = JOB.get("size") or 0
    if want:
        have = remote_size(ip, remote)
        if have and have != want:
            talk(ip, "DEL %s" % remote, timeout=30)
            log("[%s] 清掉残留临时文件（%d B != %d B）" % (ip, have, want))

    st0 = ping(ip, timeout=4.0) or {}
    JOB["_base"] = (st0.get("dl_done", 0), st0.get("dl_total", 0))
    threading.Thread(target=monitor, args=(JOB,), daemon=True).start()
    with LOCK:
        JOB["state"] = "running"
        JOB["msg"] = ""
    log("[%s] 开始推送 %s -> %s" % (ip, JOB["name"], remote))

    txt = talk(ip, "PUSH %s %s" % (url, remote), timeout=3600)
    ok = bool(txt) and txt.startswith("PUSH ") and "install rc=0" in txt

    if not ok and txt and "http 416" in txt:
        # 续传偏移超过了服务端文件长度：清掉重来一次
        log("[%s] 续传 416，删掉临时文件重推" % ip)
        talk(ip, "DEL %s" % remote, timeout=30)
        txt = talk(ip, "PUSH %s %s" % (url, remote), timeout=3600)
        ok = bool(txt) and txt.startswith("PUSH ") and "install rc=0" in txt

    m = re.search(r"dl=(\d+) (\d+)", txt or "")
    with LOCK:
        JOB["state"] = "ok" if ok else "fail"
        JOB["result"] = txt or "no response"
        JOB["t1"] = time.time()
        if m:
            JOB["done"], JOB["total"] = int(m.group(1)), int(m.group(2))

    if ok:
        log("[%s] 安装成功：%s" % (ip, txt))
        if not CFG["keep_file"]:
            talk(ip, "DEL %s" % remote, timeout=30)
            log("[%s] 已清理临时文件 %s" % (ip, remote))
    else:
        log("[%s] 失败：%s" % (ip, txt))


# ---------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    server_version = "TseedConsole/1.0"

    def log_message(self, fmt, *args):  # 静音默认访问日志
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode() or "{}")
        except ValueError:
            return {}

    def do_GET(self):
        p = urlparse(self.path)
        if p.path in ("/", "/index.html"):
            fn = os.path.join(HERE, "index.html")
            if not os.path.exists(fn):
                self._json({"error": "index.html 缺失"}, 500)
                return
            data = open(fn, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if p.path == "/api/devices":
            out = []
            for ip, meta in list(DEVICES.items()):
                st = ping(ip, timeout=2.0, tries=1)  # 页面轮询要快，抖动用缓存兜底
                row = {"ip": ip, "name": meta.get("name") or ip, "online": bool(st)}
                cached = DEV_STAT.get(ip) or {}
                if not st and cached:
                    # 探测失败但不久前还在线：保留上次已知状态，标出“几秒前”
                    row.update(cached)
                    row["online"] = False
                    row["stale_s"] = int(time.time() - cached.get("_ts", 0))
                if st:
                    row["stale_s"] = 0
                    row.update({
                        "ver": (st.get("raw", "").split()[1] if len(st.get("raw", "").split()) > 1 else ""),
                        "up_s": st.get("up_s"),
                        "dst": st.get("dst"),
                        "dl_done": st.get("dl_done", 0),
                        "dl_total": st.get("dl_total", 0),
                    })
                    i = info(ip, timeout=3.0)
                    if i:
                        row["sd_free"] = i.get("sd_free")
                        row["sd_total"] = i.get("sd_total")
                        row["ip_self"] = i.get("ip")
                    DEV_STAT[ip] = {k: v for k, v in row.items() if k not in ("ip", "name", "online", "stale_s")}
                    DEV_STAT[ip]["_ts"] = time.time()
                out.append(row)
            self._json(out)
            return

        if p.path == "/api/library":
            self._json(scan_library(force=p.query == "refresh"))
            return

        if p.path == "/api/jobs":
            with LOCK:
                self._json(sorted(JOBS.values(), key=lambda j: -j["id"])[:40])
            return

        if p.path == "/api/events":
            with LOCK:
                self._json(EVENTS[-200:])
            return

        if p.path == "/api/config":
            self._json(CFG)
            return

        self._json({"error": "not found"}, 404)

    def do_POST(self):
        p = urlparse(self.path)
        body = self._body()

        if p.path == "/api/devices":
            ip = (body.get("ip") or "").strip()
            if not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip):
                self._json({"error": "ip 不合法"}, 400)
                return
            DEVICES[ip] = {"name": (body.get("name") or ip).strip()}
            save_devices()
            log("新增设备 %s（%s）" % (ip, DEVICES[ip]["name"]))
            self._json({"ok": True})
            return

        if p.path == "/api/devices/remove":
            ip = (body.get("ip") or "").strip()
            DEVICES.pop(ip, None)
            save_devices()
            log("移除设备 %s" % ip)
            self._json({"ok": True})
            return

        if p.path == "/api/push":
            ip = (body.get("ip") or "").strip()
            url = (body.get("url") or "").strip()
            remote = (body.get("remote") or "/switch/agent/push.nsp").strip()
            name = (body.get("name") or os.path.basename(urlparse(url).path) or "nsp").strip()
            size = int(body.get("size") or 0)
            if not ip or not url:
                self._json({"error": "需要 ip 和 url"}, 400)
                return
            # 不在这里硬拦：设备可能正在息屏，任务会先挂在「等待设备上线」
            JOB = new_job(ip, url, remote, name)
            JOB["size"] = size
            threading.Thread(target=run_job, args=(JOB,), daemon=True).start()
            self._json({"ok": True, "id": JOB["id"]})
            return

        if p.path == "/api/config":
            for k in ("library", "public_host", "keep_file"):
                if k in body:
                    CFG[k] = body[k]
            if "content_port" in body:
                CFG["content_port"] = int(body["content_port"])
            self._json({"ok": True, "config": CFG})
            return

        self._json({"error": "not found"}, 404)


def main():
    ap = argparse.ArgumentParser(description="Tseed 控制台")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8088)
    ap.add_argument("--library", default=CFG["library"])
    ap.add_argument("--content-port", type=int, default=CFG["content_port"])
    ap.add_argument("--public-host", default=CFG["public_host"],
                    help="Switch 能访问到的本机地址（写进下载 URL）")
    ap.add_argument("--keep-file", action="store_true", help="安装后不删 Switch 上的临时 nsp")
    args = ap.parse_args()

    CFG["library"] = os.path.abspath(os.path.expanduser(args.library))
    CFG["content_port"] = args.content_port
    CFG["public_host"] = args.public_host
    CFG["keep_file"] = args.keep_file
    os.makedirs(CFG["library"], exist_ok=True)

    load_devices()
    ensure_content_server()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    log("控制台已启动：http://127.0.0.1:%d  库=%s  URL 主机=%s:%d"
        % (args.port, CFG["library"], CFG["public_host"], CFG["content_port"]))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("退出")


if __name__ == "__main__":
    main()
