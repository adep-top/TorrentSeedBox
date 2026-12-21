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
import datetime
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
DEFAULT_LIB = os.path.join(HERE, "library")
DEVICES_FILE = os.path.join(HERE, "devices.json")
SCENES_FILE = os.path.join(HERE, "scenes.json")

PORT = 8099
LOCK = threading.Lock()
DEV_STAT = {}   # ip -> 最近一次成功的状态快照
DEVICES = {}          # ip -> {"name": str}
JOBS = {}             # id -> dict
JOB_SEQ = [0]
EVENTS = []           # 最近事件
LIB_CACHE = {"t": 0, "files": []}
SCENES = {}           # id -> scene 定义（持久化 scenes.json）
RUNS = {}             # id -> 场景运行记录（不落盘）
RUN_SEQ = [0]
SCENE_SEQ = [0]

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


def save_scenes():
    with LOCK:
        data = dict(SCENES)
    try:
        with open(SCENES_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError as e:
        log("scenes.json 写入失败: %s" % e)


def load_scenes():
    global SCENES
    if os.path.exists(SCENES_FILE):
        try:
            with open(SCENES_FILE, encoding="utf-8") as f:
                SCENES = json.load(f)
        except (OSError, ValueError):
            SCENES = {}


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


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


# ---------------------------------------------------------------- 设备文件系统
# 全部走 v21 已有命令：LS / GET / PUT / DEL，不依赖新固件。


def dev_ls(ip, path, timeout=20):
    """列目录，返回 (entries, err)。条目形如 {'name','dir','size'}。"""
    txt = talk(ip, "LS %s" % path, timeout=timeout) or ""
    if not txt.startswith("OK"):
        return None, (txt.strip() or "no response")
    out = []
    for line in txt.splitlines():
        if not line or line in ("OK", "END"):
            continue
        if len(line) < 3 or line[1] != " ":
            continue
        kind, rest = line[0], line[2:]
        name, _, size = rest.rpartition(" ")
        if not name:
            name, size = rest, "0"
        out.append({"name": name, "dir": kind == "D", "size": int(size) if size.isdigit() else 0})
    out.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    return out, None


def dev_open_get(ip, path, timeout=30):
    """发 GET 并解析 'OK <size>' 头，返回 (socket, size, err) —— 调用方负责关闭。"""
    try:
        s = socket.create_connection((ip, PORT), timeout=10)
    except OSError as e:
        return None, 0, "连接失败: %s" % e
    s.settimeout(timeout)
    try:
        s.sendall(("GET %s\n" % path).encode())
        buf = b""
        while b"\n" not in buf:
            d = s.recv(4096)
            if not d:
                s.close()
                return None, 0, "设备没有回应"
            buf += d
            if len(buf) > 8192:
                break
        head, _, rest = buf.partition(b"\n")
        if not head.startswith(b"OK"):
            s.close()
            return None, 0, head.decode("utf-8", "replace")
        parts = head.split()
        size = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 0
        return (s, rest, size), size, None
    except OSError as e:
        try:
            s.close()
        except OSError:
            pass
        return None, 0, "读取失败: %s" % e


def dev_put(ip, path, rfile, size, timeout=600):
    """把 HTTP 请求体直接灌到设备上，返回 (ok, msg)。"""
    try:
        s = socket.create_connection((ip, PORT), timeout=10)
    except OSError as e:
        return False, "连接失败: %s" % e
    s.settimeout(timeout)
    try:
        s.sendall(("PUT %s %d\n" % (path, size)).encode())
        left = size
        while left > 0:
            chunk = rfile.read(min(65536, left))
            if not chunk:
                return False, "请求体提前结束（还差 %d B）" % left
            s.sendall(chunk)
            left -= len(chunk)
        buf = b""
        while True:
            try:
                d = s.recv(4096)
            except socket.timeout:
                break
            if not d:
                break
            buf += d
        txt = buf.decode("utf-8", "replace").strip()
        return txt.startswith("OK"), txt or "no response"
    except OSError as e:
        return False, "写入失败: %s" % e
    finally:
        try:
            s.close()
        except OSError:
            pass


def dev_del(ip, path, timeout=30):
    return (talk(ip, "DEL %s" % path, timeout=timeout) or "").strip()


# ---------------------------------------------------------------- 启动游戏（v28 applet 伴生）
# 纯 sysmodule 没有 applet 上下文，pmshellLaunchProgram 在真机上恒失败；能启动游戏的只有
# applet 侧的 tseed-bridge（appletRequestLaunchApplication 实测 rc=0x0）。这里只负责写队列文件。
QUEUE_PATH = "/switch/agent/queue.txt"
BEAT_PATH = "/switch/agent/bridge.beat"


def dev_write_text(ip, path, text, timeout=30):
    import io
    b = text.encode("utf-8") if isinstance(text, str) else text
    if not b:
        b = b"#\n"  # 设备端 PUT 不接受 0 字节，用注释行表示空
    return dev_put(ip, path, io.BytesIO(b), len(b), timeout)


def dev_read_text(ip, path, timeout=20):
    raw = talk(ip, "GET %s" % path, timeout=timeout) or ""
    if not raw.startswith("OK"):
        return ""
    nl = raw.find("\n")
    return raw[nl + 1:] if nl >= 0 else ""


def launch_queue(ip):
    """读出待启动队列（每行 16 进制 TitleID + 名字）。"""
    out = []
    for line in dev_read_text(ip, QUEUE_PATH).splitlines():
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        parts = t.split(None, 1)
        out.append({"tid": parts[0].upper(), "name": parts[1] if len(parts) > 1 else ""})
    return out


def foreground(ip, timeout=10):
    """PING 里的 fg=<TitleID>：全 0 表示没有前台应用（桌面/相册）。"""
    txt = talk(ip, "PING", timeout=timeout) or ""
    for tok in txt.split():
        if tok.startswith("fg="):
            return tok[3:].upper()
    return ""


def last_launch(ip):
    """bridge 最近一次启动尝试的结果（失败时能直接看到返回码）。"""
    txt = dev_read_text(ip, "/switch/agent/last_launch.txt", timeout=10).strip()
    if not txt:
        return None
    parts = txt.split()
    d = {"raw": txt}
    if len(parts) >= 1:
        d["tid"] = parts[0].upper()
    if len(parts) >= 2:
        d["name"] = parts[1]
    for x in parts:
        if x.startswith("rc="):
            d["rc"] = x[3:]
        if x in ("ok", "fail"):
            d["state"] = x
    return d


def bridge_status(ip):
    """tseed-bridge 是否在前台：心跳计数在 1.2 s 内变过就算活着。"""
    def beat():
        txt = dev_read_text(ip, BEAT_PATH, timeout=10).strip()
        p = txt.split()
        try:
            return int(p[0]), (int(p[1]) if len(p) > 1 else 0)
        except (IndexError, ValueError):
            return None, 0
    t1, n1 = beat()
    if t1 is None:
        return {"alive": False, "tick": None, "launched": 0, "reason": "没有心跳（bridge 没跑过）"}
    time.sleep(1.2)
    t2, n2 = beat()
    alive = t2 is not None and t2 != t1
    return {"alive": alive, "tick": t2, "launched": n2 or n1,
            "reason": "" if alive else "心跳停了（bridge 不在前台，可能在游戏里或已退出）"}


# ---------------------------------------------------------------- 游戏库


# ---------------------------------------------------------------- 应用管理（v22+）
# APP LIST 走 ncm 内容数据库，不依赖 ns（ns 的列表/control data 接口在 sysmodule
# 里返回 0xe401，已用 v22 探针确认）。名称用游戏库里的 TitleID 反查。


# 相册真实位置：真机遇到了两种情况——纯 sysNAND 在 sdmc:/Nintendo/Album，
# 而这台机器跑的是文件版 emuMMC，相册落在 /emuMMC/SD00/Nintendo/Album（同名子目录）。
ALBUM_CANDIDATES = [
    "/emuMMC/SD00/Nintendo/Album",
    "/Nintendo/Album",
]
ALBUM_ROOT = ALBUM_CANDIDATES[0]
EXPORT_DIR = os.path.join("/tmp", "tseed_exports")
MEDIA_EXT = {".jpg": "图片", ".jpeg": "图片", ".png": "图片", ".mp4": "视频", ".gif": "图片"}


def dev_simple(ip, cmd, timeout=40):
    return (talk(ip, cmd, timeout=timeout) or "").strip()


def dev_get_to_file(ip, path, out, timeout=900):
    """把设备上的一个文件整段读出来写进 out（用来打 zip），返回 (字节数, err)。"""
    got, size, err = dev_open_get(ip, path, timeout=timeout)
    if err:
        return 0, err
    sock, rest, total = got
    n = 0
    try:
        if rest:
            out.write(rest)
            n += len(rest)
        while n < total:
            d = sock.recv(262144)
            if not d:
                break
            out.write(d)
            n += len(d)
    except OSError as e:
        return n, str(e)
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return n, None


def dev_album(ip):
    """相册是 /Album/<年>/<月>/<日>/，这里递归到「装着文件的目录」为止（最多 3 层）。"""
    dirs, files = [], []
    out = []

    def walk(path, label, depth):
        entries, err = dev_ls(ip, path)
        if err:
            return
        fs = [e for e in entries if not e["dir"]]
        subs = [e for e in entries if e["dir"]]
        if fs:
            out.append({"name": label, "path": path, "count": len(fs),
                        "bytes": sum(e["size"] for e in fs), "err": None})
            return
        if depth >= 3:
            return
        for d in subs:
            walk(path + "/" + d["name"], label + "/" + d["name"], depth + 1)

    root, root_used, err = None, ALBUM_ROOT, None
    for cand in [ALBUM_CANDIDATES[0], ALBUM_CANDIDATES[1]]:
        entries, e = dev_ls(ip, cand)
        if not e and any(x["dir"] for x in entries):
            root, root_used = entries, cand
            break
    if root is None:
        return None, e or "相册目录都不可读"
    ALBUM_USED = root_used
    for e in root:
        if e["dir"]:
            walk(ALBUM_USED + "/" + e["name"], e["name"], 1)
        else:
            files.append(dict(e, path=ALBUM_USED + "/" + e["name"]))
    out.sort(key=lambda d: d["name"], reverse=True)   # 年月日，新的在前
    return {"root": ALBUM_USED, "dirs": out, "files": files}, None


def album_export(ip, path):
    """把相册里某个目录（或根目录）整个打成 zip，返回 (zip 路径, 文件数, 字节数)。"""
    entries, err = dev_ls(ip, path)
    if err:
        return None, 0, 0, err
    if not [e for e in entries if not e["dir"]]:
        return None, 0, 0, "这个目录里没有文件"
    os.makedirs(EXPORT_DIR, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z._-]+", "_", path.strip("/").replace("/", "_")) or "album"
    out_path = os.path.join(EXPORT_DIR, "%s.zip" % safe)
    count = 0
    total = 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for e in entries:
            if e["dir"]:
                continue
            full = path.rstrip("/") + "/" + e["name"]
            info = zipfile.ZipInfo(e["name"], time.localtime()[:6])
            info.file_size = e["size"]
            info.compress_type = zipfile.ZIP_STORED
            with zf.open(info, "w") as fh:
                n, e2 = dev_get_to_file(ip, full, fh)
            if e2:
                log("导出中断 %s: %s" % (full, e2))
                break
            count += 1
            total += n
    return out_path, count, total, None


ASSETS_DEFAULT = os.path.expanduser("~/Movies/tseed-assets")
# 竖版 1080x1920：背景是放大模糊铺满，前景等比缩到宽度居中，避免黑边一条横带
VERTICAL_VF = ("[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
               "crop=1080:1920,gblur=sigma=24[bg];"
               "[0:v]scale=1080:-2[fg];"
               "[bg][fg]overlay=(W-w)/2:(H-h)/2,fps=30,format=yuv420p")
IMG_EXT = {".jpg", ".jpeg", ".png", ".gif", ".bmp"}
VID_EXT = {".mp4", ".mov", ".webm", ".mkv"}


def safe_name(x):
    x = re.sub(r"[\\/:*?\"<>|\s]+", "_", (x or "").strip())
    return x.strip("._") or "untitled"


def assets_root():
    root = CFG.get("assets") or ASSETS_DEFAULT
    os.makedirs(root, exist_ok=True)
    return root


def asset_pull(ip, path, tag):
    """把设备相册里某个目录的文件拉到本地素材库，按 <tag>/<tag>-<时间>-NN.<ext> 命名。"""
    entries, err = dev_ls(ip, path)
    if err:
        return None, err
    files = [e for e in entries if not e["dir"]]
    if not files:
        return None, "这个目录里没有文件"
    root = assets_root()
    group = safe_name(tag or time.strftime("album-%Y%m%d"))
    out_dir = os.path.join(root, group)
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    got = []
    for i, e in enumerate(files, 1):
        ext = os.path.splitext(e["name"])[1].lower() or ".bin"
        name = "%s-%s-%02d%s" % (group, stamp, i, ext)
        dst = os.path.join(out_dir, name)
        with open(dst, "wb") as fh:
            n, e2 = dev_get_to_file(ip, path.rstrip("/") + "/" + e["name"], fh)
        if e2:
            log("素材拉取中断 %s: %s" % (e["name"], e2))
            break
        got.append({"name": name, "size": n})
    return {"group": group, "dir": out_dir, "files": got,
            "bytes": sum(g["size"] for g in got)}, None


def oneclick(ip, day=None, tag=None):
    """一键成片：挑相册最新（或指定）一天 → 全量拉回本地 → 自动拼竖版 mp4。"""
    t0 = time.time()
    album, err = dev_album(ip)
    if err or not album:
        return None, err or "读不到相册"
    dirs = album.get("dirs") or []
    if not dirs:
        return None, "相册里还没有任何素材目录"
    pick = None
    if day:
        for d in dirs:
            if d["name"] == day or d["path"].endswith(day):
                pick = d
                break
        if not pick:
            return None, "相册里没有 %s 这天的素材" % day
    else:
        pick = dirs[0]
    tag = tag or ("相册-" + pick["name"].replace("/", ""))
    pulled, perr = asset_pull(ip, pick["path"], tag)
    if perr:
        return None, perr
    group = pulled["group"]
    log("一键成片：%s → %s（%d 个文件 / %d B）"
        % (pick["path"], group, len(pulled["files"]), pulled["bytes"]))
    if not pulled["files"]:
        return None, "这一天没有可用的素材文件"
    comp, cerr = asset_compose(group)
    if cerr:
        return {"group": group, "pulled": {"files": len(pulled["files"]), "bytes": pulled["bytes"]},
                "error": "拉取成功但合成失败：" + cerr}
    rel = os.path.relpath(comp["file"], assets_root())
    return {
        "group": group,
        "source": pick["path"],
        "pulled": {"files": len(pulled["files"]), "bytes": pulled["bytes"]},
        "video": {"name": comp["name"], "bytes": comp["bytes"], "inputs": comp.get("inputs"),
                  "mode": comp.get("mode")},
        "url": "/api/asset/file?path=" + quote(rel),
        "seconds": round(time.time() - t0, 1),
    }, None


def asset_groups():
    root = assets_root()
    out = []
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        if not os.path.isdir(d):
            continue
        items = []
        for fn in sorted(os.listdir(d)):
            fp = os.path.join(d, fn)
            if os.path.isfile(fp):
                items.append({"name": fn, "size": os.path.getsize(fp),
                              "mtime": int(os.path.getmtime(fp))})
        if items:
            out.append({"group": name, "dir": d, "count": len(items),
                        "bytes": sum(x["size"] for x in items), "files": items})
    return {"root": root, "groups": out}


def _norm_seg(src, dst, is_image, secs=2):
    """把任意素材转成统一规格的片段：1080x1920 / 30fps / yuv420p / 48k 立体声。"""
    vf = VERTICAL_VF
    if is_image:
        cmd = ["ffmpeg", "-y", "-loop", "1", "-t", str(secs), "-i", src,
               "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
               "-filter_complex", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-c:a", "aac", "-b:a", "128k", "-shortest", dst]
    else:
        cmd = ["ffmpeg", "-y", "-i", src, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
               "-map", "0:v:0", "-map", "0:a:0?", "-map", "1:a:0",
               "-filter_complex", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-c:a", "aac", "-b:a", "128k", "-shortest", dst]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    return r.returncode == 0 and os.path.exists(dst), (r.stderr or "")[-300:]


def asset_compose_mix(group, d, imgs, vids):
    """混剪：按文件名时间顺序把视频和图片（各 2 s）串成一条竖版片子。"""
    root = assets_root()
    out_dir = os.path.join(root, "_out")
    work = os.path.join(out_dir, "seg-" + safe_name(group))
    os.makedirs(work, exist_ok=True)
    for f in os.listdir(work):
        os.remove(os.path.join(work, f))
    seq = sorted([(f, False) for f in vids] + [(f, True) for f in imgs])
    segs = []
    for i, (f, is_img) in enumerate(seq):
        seg = os.path.join(work, "seg%02d.mp4" % i)
        ok, err = _norm_seg(os.path.join(d, f), seg, is_img)
        if not ok:
            return None, "转码失败 %s：%s" % (f, err)
        segs.append(seg)
    lst = os.path.join(work, "list.txt")
    with open(lst, "w") as fh:
        for seg in segs:
            fh.write("file '%s'\n" % seg)
    out = os.path.join(out_dir, "%s-mix-%s.mp4" % (safe_name(group), time.strftime("%Y%m%d-%H%M%S")))
    cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", out]
    log("混剪 %s：%d 段（%d 视频 / %d 图片）" % (group, len(segs), len(vids), len(imgs)))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    if r.returncode != 0 or not os.path.exists(out):
        return None, (r.stderr or "")[-500:]
    return {"ok": True, "file": out, "mode": "mix", "inputs": len(segs),
            "bytes": os.path.getsize(out), "name": os.path.basename(out)}, None


def asset_compose(group, mode="auto"):
    """把一组素材拼成 1080x1920 竖版 mp4：图片走轮播（每张 2s），视频走拼接。"""
    root = assets_root()
    d = os.path.join(root, safe_name(group))
    if not os.path.isdir(d):
        return None, "没有这个素材组"
    files = [f for f in sorted(os.listdir(d)) if os.path.isfile(os.path.join(d, f))]
    imgs = [f for f in files if os.path.splitext(f)[1].lower() in IMG_EXT]
    vids = [f for f in files if os.path.splitext(f)[1].lower() in VID_EXT]
    if mode == "auto":
        if imgs and vids:
            mode = "mix"
        elif imgs:
            mode = "slideshow"
        elif vids:
            mode = "concat"
        else:
            mode = ""
    if not mode:
        return None, "这组里既没有图片也没有视频"
    if mode == "mix":
        return asset_compose_mix(group, d, imgs, vids)
    out_dir = os.path.join(root, "_out")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "%s-%s.mp4" % (safe_name(group), time.strftime("%Y%m%d-%H%M%S")))
    if mode == "slideshow":
        seq = imgs or []
        if not seq:
            return None, "没有图片可以拼"
        lst = os.path.join(out_dir, "list-%s.txt" % safe_name(group))
        with open(lst, "w") as fh:
            for f in seq:
                fh.write("file '%s'\nduration 2\n" % os.path.join(d, f).replace("'", "'\\''"))
            fh.write("file '%s'\n" % os.path.join(d, seq[-1]).replace("'", "'\\''"))
        cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
               "-filter_complex", VERTICAL_VF, "-an",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart", out]
    else:
        seq = vids or []
        if not seq:
            return None, "没有视频可以拼"
        lst = os.path.join(out_dir, "list-%s.txt" % safe_name(group))
        with open(lst, "w") as fh:
            for f in seq:
                fh.write("file '%s'\n" % os.path.join(d, f).replace("'", "'\\''"))
        cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
               "-filter_complex", VERTICAL_VF,
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-c:a", "aac", "-movflags", "+faststart", out]
    log("合成 %s (%s, %d 个文件)" % (group, mode, len(seq)))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0 or not os.path.exists(out):
        return None, (r.stderr or "")[-500:]
    return {"ok": True, "file": out, "mode": mode, "inputs": len(seq),
            "bytes": os.path.getsize(out), "name": os.path.basename(out)}, None


# ---------------------------------------------------------------- 场景编排（P8）
# 动作白名单见 docs/15 §11.3；不新增设备端命令，被否掉的截屏/连拍/录屏不进表。

SCENE_STEP_TYPES = ("launch", "wait", "pull_album", "compose", "note", "exit_app")
SCENE_MODES = ("auto", "slideshow", "concat", "mix")
TID_RE = re.compile(r"^[0-9A-Fa-f]{16}$")


class StepFail(Exception):
    """单步失败：带明确错误信息，执行器按 on_error 决定中止还是继续。"""


def validate_scene(body):
    """校验并归一化场景定义，返回 (scene, None) 或 (None, 错误信息)。"""
    if not isinstance(body, dict):
        return None, "请求体不是对象"
    name = str(body.get("name") or "").strip()
    if not name:
        return None, "场景名不能为空"
    dev = body.get("device") or {}
    if not isinstance(dev, dict):
        return None, "device 必须是对象"
    ip = str(dev.get("ip") or "").strip()
    alias = str(dev.get("alias") or "").strip()
    on_error = str(body.get("on_error") or "abort").strip()
    if on_error not in ("abort", "continue"):
        return None, "on_error 只能是 abort / continue"
    raw_steps = body.get("steps") or []
    if not isinstance(raw_steps, list):
        return None, "steps 必须是数组"
    steps = []
    for i, st in enumerate(raw_steps):
        if not isinstance(st, dict):
            return None, "第 %d 步不是对象" % (i + 1)
        t = str(st.get("type") or "").strip()
        if t not in SCENE_STEP_TYPES:
            return None, "第 %d 步动作类型非法：%s" % (i + 1, t)
        params = st.get("params") or {}
        if not isinstance(params, dict):
            return None, "第 %d 步 params 必须是对象" % (i + 1)
        if t == "launch":
            tid = str(params.get("title_id") or "").strip().upper()
            if not TID_RE.match(tid):
                return None, "第 %d 步 TitleID 应为 16 位十六进制" % (i + 1)
            params["title_id"] = tid
            params["name"] = str(params.get("name") or "").strip().replace("\n", " ")
        elif t == "wait":
            until = str(params.get("until") or "").strip()
            if until != "online":
                try:
                    secs = float(params.get("seconds"))
                    if secs < 0:
                        raise ValueError
                except (TypeError, ValueError):
                    return None, "第 %d 步 wait 需要 seconds 数字或 until=online" % (i + 1)
                params["seconds"] = secs
        elif t == "pull_album":
            tag = str(params.get("tag") or "").strip()
            if not tag:
                return None, "第 %d 步 pull_album 需要 tag" % (i + 1)
            for k in ("path", "day", "filter"):
                params[k] = str(params.get(k) or "").strip()
        elif t == "compose":
            group = str(params.get("group") or "").strip()
            if not group:
                return None, "第 %d 步 compose 需要 group" % (i + 1)
            mode = str(params.get("mode") or "auto").strip()
            if mode not in SCENE_MODES:
                return None, "第 %d 步 compose mode 非法" % (i + 1)
            params["mode"] = mode
        elif t == "note":
            if not str(params.get("text") or "").strip():
                return None, "第 %d 步 note 需要 text" % (i + 1)
        elif t == "exit_app":
            pass  # 无参数：关闭当前前台应用（pgl 强杀，见 15 §11.3）
        steps.append({"id": str(st.get("id") or "s%d" % (i + 1)),
                      "type": t, "params": params})
    scene = {
        "name": name,
        "device": {"ip": ip, "alias": alias},
        "title_id": str(body.get("title_id") or "").strip().upper(),
        "game": str(body.get("game") or "").strip(),
        "on_error": on_error,
        "steps": steps,
    }
    return scene, None


def gen_scene_id():
    SCENE_SEQ[0] += 1
    return "scene-%s-%02d" % (time.strftime("%Y%m%d-%H%M%S"), SCENE_SEQ[0])


def _probe_video_secs(fp):
    """尽力读视频时长；ffprobe 不可用或读不到就返回 None，不引新依赖。"""
    if not os.path.isfile(fp):
        return None
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=noprint_wrappers=1:nokey=1", fp],
                           capture_output=True, text=True, timeout=15)
        v = (r.stdout or "").strip()
        return round(float(v), 2) if v else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def manifest_path(group):
    return os.path.join(assets_root(), safe_name(group), "manifest.json")


def _read_manifest(fp):
    try:
        with open(fp, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_manifest(fp, m):
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with open(fp, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)


def write_manifest_skeleton(scene, album_dir, pulled):
    group = pulled["group"]
    inputs = []
    for f in pulled["files"]:
        ext = os.path.splitext(f["name"])[1].lower()
        kind = "image" if ext in IMG_EXT else ("video" if ext in VID_EXT else "file")
        dur = _probe_video_secs(os.path.join(pulled["dir"], f["name"])) if kind == "video" else None
        inputs.append({"file": f["name"], "kind": kind, "size": f["size"],
                       "duration_sec": dur, "source": album_dir})
    m = {
        "schema_version": "1",
        "scene": {"id": scene["id"], "name": scene["name"],
                  "title_id": scene.get("title_id") or "", "game": scene.get("game") or ""},
        "device": {"ip": scene["device"].get("ip") or "",
                   "alias": scene["device"].get("alias") or ""},
        "captured_at": now_iso(),
        "source": {"album_dir": album_dir, "transported": "network"},
        "spec": {"resolution": "1080x1920", "fps": 30, "pix_fmt": "yuv420p",
                 "audio": "aac 48kHz stereo", "container": "mp4"},
        "inputs": inputs,
        "output": None,
        "notes": "",
    }
    _write_manifest(manifest_path(group), m)


def backfill_manifest(group, comp):
    fp = manifest_path(group)
    m = _read_manifest(fp)
    if m is None:
        m = {"schema_version": "1", "scene": {}, "device": {}, "captured_at": now_iso(),
             "source": {}, "spec": {}, "inputs": [], "output": None, "notes": ""}
    rel = os.path.relpath(comp["file"], assets_root())
    m["output"] = {"file": rel, "mode": comp.get("mode"),
                   "seconds": _probe_video_secs(comp["file"]),
                   "bytes": comp["bytes"], "inputs": comp.get("inputs")}
    _write_manifest(fp, m)


def append_note_to_manifest(group, text):
    fp = manifest_path(group)
    m = _read_manifest(fp)
    if m is None:
        return
    m["notes"] = (m.get("notes") + "\n" + text).strip()
    _write_manifest(fp, m)


def _scene_ip(scene):
    ip = (scene.get("device") or {}).get("ip") or ""
    if not ip:
        raise StepFail("场景没有指定设备")
    return ip


def exec_step(scene, rstep, ctx):
    t = rstep["type"]
    p = rstep["params"]
    if t == "note":
        text = p["text"]
        log("[场景备注] %s" % text)
        if ctx.get("group"):
            append_note_to_manifest(ctx["group"], text)
        return {"note": text}, text

    ip = _scene_ip(scene)

    if t == "launch":
        if not ping(ip, timeout=3.0, tries=1):
            raise StepFail("设备离线：%s" % ip)
        tid = p["title_id"]
        name = p.get("name") or scene.get("game") or tid
        ok, msg = dev_write_text(ip, QUEUE_PATH, "%s %s\n" % (tid, name))
        if not ok:
            raise StepFail("写启动队列失败：%s" % msg)
        deadline = time.time() + 30
        last = None
        while time.time() < deadline:
            time.sleep(2)
            last = last_launch(ip)
            if last and last.get("tid") == tid:
                if last.get("state") == "ok" or last.get("rc") == "0x0":
                    break
                if last.get("state") == "fail":
                    raise StepFail("启动失败：%s" % (last.get("raw") or "rc 异常"))
        else:
            raise StepFail("启动超时：%s" % (last.get("raw") if last else "无 last_launch 记录"))
        return {"group": None, "video": None}, "last_launch %s" % (last.get("raw") or "")

    if t == "wait":
        if p.get("until") == "online":
            deadline = time.time() + CFG.get("wait_device_s", 1800)
            while time.time() < deadline:
                if ping(ip, timeout=2.5, tries=1):
                    return None, "设备已上线"
                time.sleep(8)
            raise StepFail("等待设备上线超时")
        secs = float(p["seconds"])
        time.sleep(min(secs, 3600))
        return None, "等待 %s 秒" % secs

    if t == "pull_album":
        path = p.get("path") or ""
        if not path:
            raise StepFail("pull_album 需要相册目录 path")
        pulled, err = asset_pull(ip, path, p["tag"])
        if err:
            raise StepFail(err)
        write_manifest_skeleton(scene, path, pulled)
        return pulled, "收回 %d 个文件（%d B）→ %s" % (
            len(pulled["files"]), pulled["bytes"], pulled["group"])

    if t == "compose":
        group = p.get("group") or ctx.get("group")
        if not group:
            raise StepFail("compose 需要素材组")
        comp, err = asset_compose(group, p.get("mode") or "auto")
        if err:
            raise StepFail(err)
        backfill_manifest(group, comp)
        rel = os.path.relpath(comp["file"], assets_root())
        return {"group": group, "file": rel, "name": comp["name"],
                "bytes": comp["bytes"], "inputs": comp.get("inputs"),
                "mode": comp.get("mode")}, "成片 %s" % comp["name"]

    if t == "exit_app":
        if not ping(ip, timeout=3.0, tries=1):
            raise StepFail("设备离线：%s" % ip)
        res = dev_app_exit(ip)
        pid = res.get("pgl_pid", 0)
        term = res.get("pgl_term", -1)
        if pid and term == 0:
            return res, "pgl 强杀成功 pid=0x%x（强杀后可能需按 OK 关「软件已关闭」错误框）" % pid
        if not pid:
            return res, "桌面无前台应用（pgl_pid=0），未终止"
        raise StepFail("pgl 终止失败：pgl_term=0x%x" % term)

    raise StepFail("未知动作类型：%s" % t)


def run_scene(scene):
    with LOCK:
        RUN_SEQ[0] += 1
        rid = RUN_SEQ[0]
        run = {"id": rid, "scene_id": scene["id"], "scene_name": scene["name"],
               "ip": (scene.get("device") or {}).get("ip") or "",
               "state": "running", "started_at": now_iso(), "finished_at": "",
               "msg": "", "steps": []}
        for st in scene["steps"]:
            run["steps"].append({"id": st["id"], "type": st["type"], "params": st["params"],
                                 "state": "pending", "started_at": "", "finished_at": "",
                                 "msg": "", "output": None})
        RUNS[rid] = run
    log("场景「%s」开始运行（%d 步）" % (scene["name"], len(run["steps"])))
    ctx = {"group": None}
    aborted = False
    for rstep in run["steps"]:
        if aborted:
            break
        rstep["state"] = "running"
        rstep["started_at"] = now_iso()
        log("[场景] %s / 步 %s（%s）开始" % (scene["name"], rstep["id"], rstep["type"]))
        try:
            out, msg = exec_step(scene, rstep, ctx)
            rstep["state"] = "done"
            rstep["msg"] = msg
            rstep["output"] = out
            if isinstance(out, dict) and out.get("group"):
                ctx["group"] = out["group"]
            log("[场景] %s / 步 %s 完成：%s" % (scene["name"], rstep["id"], msg))
        except StepFail as e:
            fail_msg = str(e)
            rstep["msg"] = fail_msg
            if scene["on_error"] == "abort":
                rstep["state"] = "fail"
                aborted = True
                log("[场景] %s / 步 %s 失败，按 abort 中止：%s" % (
                    scene["name"], rstep["id"], fail_msg))
            else:
                rstep["state"] = "skip"
                log("[场景] %s / 步 %s 失败，按 continue 跳过：%s" % (
                    scene["name"], rstep["id"], fail_msg))
        except Exception as e:  # 兜底：任何意外都不能让线程崩掉
            fail_msg = "内部错误：%s" % e
            rstep["msg"] = fail_msg
            rstep["state"] = "fail"
            aborted = True
            log("[场景] %s / 步 %s 异常：%s" % (scene["name"], rstep["id"], fail_msg))
        rstep["finished_at"] = now_iso()
    with LOCK:
        if aborted:
            run["state"] = "fail"
            run["msg"] = "场景中止（on_error=abort）"
        else:
            run["state"] = "done"
            run["msg"] = "全部步骤结束"
        run["finished_at"] = now_iso()
        for k in sorted(RUNS.keys())[:-50]:  # 只保留最近 50 条运行记录
            RUNS.pop(k, None)
    log("场景「%s」结束：%s" % (scene["name"], run["msg"]))


def tid_name_map():
    """TitleID -> 可读名字，来自 --library 扫描结果。"""
    m = {}
    for f in scan_library():
        base = os.path.basename(f["rel"])
        hit = re.search(r"([0-9A-Fa-f]{16})", base)
        if not hit:
            continue
        tid = hit.group(1).upper()
        if tid in m:
            continue
        nm = base[:hit.start()]
        nm = re.sub(r"\.(nsp|xci)$", "", nm, flags=re.I)
        nm = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", nm).strip(" .-_[]")
        if nm:
            m[tid] = nm
    return m


def dev_apps(ip, timeout=90):
    """返回 (apps, err)。apps 项：tid/name/app/patch/dlc/storage。"""
    txt = talk(ip, "APP LIST", timeout=timeout) or ""
    if "OK" not in txt:
        return None, (txt.strip() or "no response")
    groups = {}
    for line in txt.splitlines():
        if not line.startswith("A "):
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            tid = parts[1].upper()
            ver = int(parts[2].split("=", 1)[1])
            storage = parts[3].split("=", 1)[1]
            mt = parts[4].split("=", 1)[1]
        except (IndexError, ValueError):
            continue
        g = groups.setdefault(tid, {"tid": tid, "app": None, "patch": None,
                                    "dlc": 0, "storage": storage})
        if mt == "80":
            g["app"] = ver
        elif mt == "81":
            g["patch"] = ver
        elif mt == "82":
            g["dlc"] += 1
    names = tid_name_map()
    out = []
    for tid, g in groups.items():
        if tid.startswith("010000000000"):   # 系统组件，不列给用户
            continue
        g["name"] = names.get(tid, "")
        out.append(g)
    out.sort(key=lambda g: (g["name"] or "~", g["tid"]))
    return out, None


def dev_app_exit(ip, timeout=20):
    """发 APP EXIT，解析 pgl/pmshell 两路径 init/pid/term rc（真机闭环见 13 D17）。"""
    txt = talk(ip, "APP EXIT", timeout=timeout) or ""
    d = {"raw": txt.strip()}
    for k in ("pgl_init", "pgl_pid", "pgl_term", "psh_init", "psh_pid", "psh_term"):
        m = re.search(r"\b%s=(0x[0-9a-fA-F]+|\d+)\b" % k, txt)
        if m:
            v = m.group(1)
            d[k] = int(v, 16) if v.lower().startswith("0x") else int(v)
    return d


def dev_power(ip, timeout=20):
    txt = talk(ip, "PWR", timeout=timeout) or ""
    d = {"raw": txt.strip()}
    for k in ("battery", "charger", "pcb_mc", "soc_mc", "sd_free", "ip"):
        m = re.search(r"\b%s=(-?\d+|\d+\.\d+|[\d.]+)\b" % k, txt)
        if m:
            try:
                d[k] = float(m.group(1))
            except ValueError:
                d[k] = m.group(1)
    return d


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

        if p.path == "/api/apps":
            q = parse_qs(p.query)
            ip = (q.get("ip") or [""])[0]
            if not ip:
                self._json({"error": "缺少 ip"}, 400)
                return
            apps, err = dev_apps(ip)
            self._json({"error": err, "apps": apps or [], "count": len(apps or [])})
            return

        if p.path == "/api/power":
            q = parse_qs(p.query)
            ip = (q.get("ip") or [""])[0]
            if not ip:
                self._json({"error": "缺少 ip"}, 400)
                return
            self._json(dev_power(ip))
            return

        if p.path == "/api/fg":
            q = parse_qs(p.query)
            ip = (q.get("ip") or [""])[0]
            if not ip:
                self._json({"error": "缺少 ip"}, 400)
                return
            self._json({"fg": foreground(ip)})
            return

        if p.path == "/api/launch":
            q = parse_qs(p.query)
            ip = (q.get("ip") or [""])[0]
            if not ip:
                self._json({"error": "缺少 ip"}, 400)
                return
            self._json({"queue": launch_queue(ip), "bridge": bridge_status(ip), "last": last_launch(ip)})
            return

        if p.path == "/api/assets":
            self._json(asset_groups())
            return

        if p.path == "/api/asset/file":
            q = parse_qs(p.query)
            rel = unquote((q.get("path") or [""])[0])
            root = os.path.abspath(assets_root())
            fn = os.path.abspath(os.path.join(root, rel)) if rel else ""
            if not fn.startswith(root + os.sep) or not os.path.isfile(fn):
                self._json({"error": "没有这个文件"}, 404)
                return
            data = open(fn, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4" if fn.endswith(".mp4") else "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % quote(os.path.basename(fn)))
            self.end_headers()
            self.wfile.write(data)
            return

        if p.path == "/api/album":
            q = parse_qs(p.query)
            ip = (q.get("ip") or [""])[0]
            if not ip:
                self._json({"error": "缺少 ip"}, 400)
                return
            data, err = dev_album(ip)
            self._json({"error": err, **(data or {})})
            return

        if p.path == "/api/album/export":
            q = parse_qs(p.query)
            ip = (q.get("ip") or [""])[0]
            path = unquote((q.get("path") or [""])[0]) or ALBUM_ROOT
            if not ip:
                self._json({"error": "缺少 ip"}, 400)
                return
            log("[%s] 导出相册 %s" % (ip, path))
            fn, cnt, total, err = album_export(ip, path)
            if err:
                self._json({"error": err}, 409)
                return
            name = os.path.basename(fn)
            log("[%s] 导出完成 %s 个文件 %d B → %s" % (ip, cnt, total, fn))
            self._json({"ok": True, "file": fn, "name": name, "count": cnt, "bytes": total,
                        "url": "/api/album/zip?name=" + quote(name)})
            return

        if p.path == "/api/album/zip":
            q = parse_qs(p.query)
            name = os.path.basename(unquote((q.get("name") or [""])[0]))
            fn = os.path.join(EXPORT_DIR, name)
            if not name.endswith(".zip") or not os.path.exists(fn):
                self._json({"error": "没有这个导出包"}, 404)
                return
            data = open(fn, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % quote(name))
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

        if p.path == "/api/fs":
            ip = (p.query and dict(x.split("=", 1) for x in p.query.split("&") if "=" in x).get("ip") or "")
            path = unquote(dict(x.split("=", 1) for x in p.query.split("&") if "=" in x).get("path") or "/")
            ip = unquote(ip)
            entries, err = dev_ls(ip, path)
            if err:
                self._json({"error": err, "path": path}, 409)
            else:
                self._json({"path": path, "entries": entries})
            return

        if p.path == "/api/fs/download":
            q = dict(x.split("=", 1) for x in p.query.split("&") if "=" in x)
            ip = unquote(q.get("ip") or "")
            path = unquote(q.get("path") or "")
            got, size, err = dev_open_get(ip, path)
            if err:
                self._json({"error": err}, 409)
                return
            sock, rest, total = got
            name = os.path.basename(path.rstrip("/")) or "file"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(total))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % quote(name))
            self.end_headers()
            try:
                if rest:
                    self.wfile.write(rest)
                while True:
                    d = sock.recv(65536)
                    if not d:
                        break
                    self.wfile.write(d)
            except OSError as e:
                log("下载中断 %s: %s" % (path, e))
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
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

        parts = [x for x in p.path.split("/") if x]

        if parts == ["api", "scenes"]:
            with LOCK:
                self._json(list(SCENES.values()))
            return

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "scenes":
            sid = unquote(parts[2])
            with LOCK:
                sc = SCENES.get(sid)
            if not sc:
                self._json({"error": "没有这个场景"}, 404)
                return
            self._json(sc)
            return

        if parts == ["api", "runs"]:
            with LOCK:
                self._json(sorted(RUNS.values(), key=lambda r: -r["id"])[:50])
            return

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "scenes" and parts[3] == "runs":
            sid = unquote(parts[2])
            with LOCK:
                out = [r for r in RUNS.values() if r["scene_id"] == sid]
            self._json(sorted(out, key=lambda r: -r["id"])[:50])
            return

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "assets" and parts[3] == "manifest":
            group = unquote(parts[2])
            fp = manifest_path(group)
            root = os.path.abspath(assets_root())
            if not os.path.abspath(fp).startswith(root + os.sep) or not os.path.isfile(fp):
                self._json({"error": "没有这个素材组的 manifest"}, 404)
                return
            m = _read_manifest(fp)
            if m is None:
                self._json({"error": "manifest 读取失败"}, 404)
                return
            self._json(m)
            return

        self._json({"error": "not found"}, 404)

    def do_POST(self):
        p = urlparse(self.path)

        if p.path == "/api/fs/upload":
            q = dict(x.split("=", 1) for x in p.query.split("&") if "=" in x)
            ip = unquote(q.get("ip") or "")
            path = unquote(q.get("path") or "")
            size = int(self.headers.get("Content-Length") or 0)
            if not ip or not path or size <= 0:
                self._json({"error": "需要 ip、path 和文件内容"}, 400)
                return
            log("[%s] 上传 %s（%d B）" % (ip, path, size))
            ok, msg = dev_put(ip, path, self.rfile, size)
            log("[%s] 上传%s：%s" % (ip, "成功" if ok else "失败", msg))
            self._json({"ok": ok, "msg": msg}, 200 if ok else 409)
            return

        body = self._body()

        if p.path == "/api/scenes":
            scene, err = validate_scene(body)
            if err:
                self._json({"error": err}, 400)
                return
            sid = (body.get("id") or "").strip()
            if sid and sid in SCENES:
                scene["id"] = sid
                scene["created_at"] = SCENES[sid].get("created_at") or now_iso()
            else:
                scene["id"] = gen_scene_id()
                scene["created_at"] = now_iso()
            with LOCK:
                SCENES[scene["id"]] = scene
            save_scenes()
            log("场景已保存：%s（%d 步）" % (scene["name"], len(scene["steps"])))
            self._json({"ok": True, "scene": scene})
            return

        sparts = [x for x in p.path.split("/") if x]
        if len(sparts) == 4 and sparts[0] == "api" and sparts[1] == "scenes" and sparts[3] == "run":
            sid = unquote(sparts[2])
            with LOCK:
                scene = SCENES.get(sid)
            if not scene:
                self._json({"error": "没有这个场景"}, 404)
                return
            threading.Thread(target=run_scene, args=(dict(scene),), daemon=True).start()
            self._json({"ok": True, "scene_id": sid})
            return

        if p.path == "/api/oneclick":
            ip = (body.get("ip") or "").strip()
            day = (body.get("day") or "").strip() or None
            tag = (body.get("tag") or "").strip() or None
            if not ip:
                self._json({"error": "需要 ip"}, 400)
                return
            log("[%s] 一键成片%s" % (ip, ("（" + day + "）") if day else ""))
            out, err = oneclick(ip, day, tag)
            if err:
                log("[%s] 一键成片失败：%s" % (ip, err))
                self._json({"error": err}, 400)
                return
            self._json(out)
            return

        if p.path == "/api/asset/pull":
            ip = (body.get("ip") or "").strip()
            path = (body.get("path") or "").strip()
            tag = (body.get("tag") or "").strip()
            if not ip or not path:
                self._json({"error": "需要 ip 和 path"}, 400)
                return
            log("[%s] 收集素材 %s → %s" % (ip, path, tag or "auto"))
            data, err = asset_pull(ip, path, tag)
            self._json({"error": err, **(data or {})}, 200 if not err else 409)
            return

        if p.path == "/api/asset/compose":
            group = (body.get("group") or "").strip()
            if not group:
                self._json({"error": "需要 group"}, 400)
                return
            data, err = asset_compose(group, (body.get("mode") or "auto").strip())
            self._json({"error": err, **(data or {})}, 200 if not err else 409)
            return

        if p.path == "/api/fs/delete":
            ip = (body.get("ip") or "").strip()
            path = (body.get("path") or "").strip()
            confirm = (body.get("confirm") or "").strip()
            if not ip or not path:
                self._json({"error": "需要 ip 和 path"}, 400)
                return
            if confirm != path:   # 危险操作：请求体必须原样带上路径
                self._json({"error": "危险操作，confirm 必须等于要删除的路径"}, 400)
                return
            reply = dev_del(ip, path)
            ok = reply.startswith("DEL rc=0x00000000")
            log("[%s] 删除 %s → %s" % (ip, path, reply or "无回应"))
            self._json({"ok": ok, "msg": reply}, 200 if ok else 409)
            return

        if p.path == "/api/fs/mkdir":
            ip = (body.get("ip") or "").strip()
            path = (body.get("path") or "").strip()
            if not ip or not path:
                self._json({"error": "需要 ip 和 path"}, 400)
                return
            reply = dev_simple(ip, "MKDIR " + path)
            ok = "rc=0x00000000" in reply
            log("[%s] 新建目录 %s → %s" % (ip, path, reply or "无回应"))
            self._json({"ok": ok, "msg": reply}, 200 if ok else 409)
            return

        if p.path == "/api/fs/rename":
            ip = (body.get("ip") or "").strip()
            src = (body.get("src") or "").strip()
            dst = (body.get("dst") or "").strip()
            if not (ip and src and dst):
                self._json({"error": "需要 ip、src、dst"}, 400)
                return
            reply = dev_simple(ip, "MV %s %s" % (src, dst))
            ok = "rc=0x00000000" in reply
            log("[%s] 移动/改名 %s → %s ：%s" % (ip, src, dst, reply or "无回应"))
            self._json({"ok": ok, "msg": reply}, 200 if ok else 409)
            return

        if p.path == "/api/reboot":
            ip = (body.get("ip") or "").strip()
            if not ip:
                self._json({"error": "需要 ip"}, 400)
                return
            txt = talk(ip, "REBOOT", timeout=10) or ""
            log("[%s] 重启：%s" % (ip, txt.strip() or "已发出"))
            self._json({"ok": txt.startswith("REBOOT"), "msg": txt.strip()})
            return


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

        if p.path == "/api/launch":
            ip = (body.get("ip") or "").strip()
            tid = (body.get("tid") or "").strip().upper()
            name = (body.get("name") or "").strip().replace("\n", " ")
            action = (body.get("action") or "now").strip()
            if not ip:
                self._json({"error": "需要 ip"}, 400)
                return
            if action == "clear":
                ok, msg = dev_write_text(ip, QUEUE_PATH, "#\n")
                log("[%s] 清空启动队列：%s" % (ip, msg))
                self._json({"ok": ok, "msg": msg, "queue": launch_queue(ip)})
                return
            if not re.match(r"^[0-9A-F]{16}$", tid):
                self._json({"error": "TitleID 应是 16 位十六进制"}, 400)
                return
            line = "%s %s\n" % (tid, name or tid)
            if action == "append":
                cur = launch_queue(ip)
                text = "".join("%s %s\n" % (x["tid"], x["name"]) for x in cur) + line
            else:
                text = line
            ok, msg = dev_write_text(ip, QUEUE_PATH, text)
            log("[%s] 排队启动 %s（%s）：%s" % (ip, tid, action, msg))
            self._json({"ok": ok, "msg": msg, "queue": launch_queue(ip)})
            return

        if p.path == "/api/app/uninstall":
            ip = (body.get("ip") or "").strip()
            tid = (body.get("tid") or "").strip().upper()
            cf = (body.get("confirm") or "").strip().upper()
            if not ip or not tid:
                self._json({"error": "需要 ip 和 tid"}, 400)
                return
            if cf != tid:
                self._json({"error": "confirm 必须等于 TitleID（%s）" % tid}, 400)
                return
            log("[%s] 卸载应用 %s" % (ip, tid))
            r = talk(ip, "APP DEL %s" % tid, timeout=180) or ""
            log("[%s] 卸载返回：%s" % (ip, r.strip()))
            self._json({"result": r.strip()})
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

    def do_DELETE(self):
        p = urlparse(self.path)
        parts = [x for x in p.path.split("/") if x]
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "scenes":
            sid = unquote(parts[2])
            with LOCK:
                sc = SCENES.pop(sid, None)
            if not sc:
                self._json({"error": "没有这个场景"}, 404)
                return
            save_scenes()
            log("场景已删除：%s" % sc["name"])
            self._json({"ok": True})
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
    ap.add_argument("--assets", default=ASSETS_DEFAULT, help="素材库目录（默认 ~/Movies/tseed-assets）")
    args = ap.parse_args()

    CFG["library"] = os.path.abspath(os.path.expanduser(args.library))
    CFG["content_port"] = args.content_port
    CFG["public_host"] = args.public_host
    CFG["keep_file"] = args.keep_file
    CFG["assets"] = os.path.abspath(os.path.expanduser(args.assets))
    os.makedirs(CFG["assets"], exist_ok=True)
    os.makedirs(CFG["library"], exist_ok=True)

    load_devices()
    load_scenes()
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
