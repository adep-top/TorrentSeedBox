#!/usr/bin/env python3
"""tseed-agent 远程控制台（TCP 8099）

用法：
  switch_ctl.py ping
  switch_ctl.py ls  /switch/agent
  switch_ctl.py get /switch/agent/sys14.log            # 打印文本，或 -o 存文件
  switch_ctl.py get /atmosphere/contents/010000000000bda2/exefs.nsp -o /tmp/e.nsp
  switch_ctl.py put /switch/agent/x.nsp  /tmp/x.nsp
  switch_ctl.py cpy /switch/agent/x.nsp  /atmosphere/contents/010000000000bda2/exefs.nsp
  switch_ctl.py del /switch/agent/x.nsp
  switch_ctl.py reboot
  switch_ctl.py deploy /tmp/syX.nsp      # 上传 → 校验 sha1 → 写入 contents → 重启

环境变量 TSEED_HOST（默认 10.0.99.229）、TSEED_PORT（默认 8099）。
"""
import argparse
import hashlib
import os
import socket
import sys
import time

HOST = os.environ.get("TSEED_HOST", "10.0.99.229")
PORT = int(os.environ.get("TSEED_PORT", "8099"))
CONTENT_DIR = "/atmosphere/contents/010000000000bda2"


def _conn(timeout):
    s = socket.socket()
    s.settimeout(timeout)
    s.connect((HOST, PORT))
    return s


def _read_all(s, timeout):
    s.settimeout(timeout)
    buf = b""
    while True:
        try:
            d = s.recv(65536)
        except socket.timeout:
            break
        if not d:
            break
        buf += d
    return buf


def raw(cmd, timeout=20):
    s = _conn(timeout)
    s.sendall(cmd.encode() + b"\n")
    try:
        return _read_all(s, timeout)
    finally:
        s.close()


def ping():
    return raw("PING", 6).decode(errors="replace").strip()


def put(path, data, timeout=60):
    s = _conn(timeout)
    s.sendall(("PUT %s %d\n" % (path, len(data))).encode())
    sent = 0
    while sent < len(data):
        sent += s.send(data[sent:sent + 16384])
    try:
        return _read_all(s, timeout)
    finally:
        s.close()


def get(path, timeout=60):
    s = _conn(timeout)
    s.sendall(("GET %s\n" % path).encode())
    buf = b""
    total = None
    s.settimeout(timeout)
    while True:
        try:
            d = s.recv(65536)
        except socket.timeout:
            break
        if not d:
            break
        buf += d
        if total is None and b"\n" in buf:
            hdr = buf.split(b"\n", 1)[0]
            if not hdr.startswith(b"OK"):
                s.close()
                return None, hdr
            total = int(hdr.split()[2])
            buf = buf.split(b"\n", 1)[1]
        if total is not None and len(buf) >= total:
            break
    s.close()
    if total is None:
        return None, buf
    return buf[:total], b"OK %d" % total


def wait_version(token, deadline=90):
    t0 = time.time()
    while time.time() - t0 < deadline:
        try:
            p = ping()
            if token in p:
                return p
        except OSError:
            pass
        time.sleep(4)
    return None


def retry(fn, n=3, delay=3):
    last = None
    for i in range(n):
        try:
            return fn()
        except OSError as e:
            last = e
            time.sleep(delay)
    raise last


def deploy(local, restart=True):
    """暂存 → 校验 → CPY 到 contents → 校验 → 重启。

    只做 CPY 而不是直接覆盖运行中的 exefs.nsp：CPY 失败时现场文件保持不变，
    模块不会因为半个文件而彻底起不来。
    """
    data = open(local, "rb").read()
    want = hashlib.sha1(data).hexdigest()
    print("本地 : %d B  sha1 %s" % (len(data), want))
    stage = "/switch/agent/%s" % os.path.basename(local)

    print("上传 :", retry(lambda: put(stage, data, 120)).decode(errors="replace").strip())
    back, hdr = retry(lambda: get(stage, 120))
    if not back or hashlib.sha1(back).hexdigest() != want:
        print("暂存校验失败，中止（现场未改动）")
        return False
    print("暂存校验 OK")

    # 直接向已存在的 exefs.nsp 写入会返回 0xd401；先写新文件再原子改名，旧版留作回滚。
    tmp = CONTENT_DIR + "/exefs.nsp.new"
    old = CONTENT_DIR + "/exefs.old.nsp"
    dst = CONTENT_DIR + "/exefs.nsp"
    def _copy_tmp():
        try:
            raw("DEL " + tmp, 20)
        except OSError:
            pass
        out = raw("CPY %s %s" % (stage, tmp), 180).decode(errors="replace").strip()
        if out.startswith("ERR"):
            raise OSError(out)
        return out
    print("安装 :", retry(_copy_tmp, n=5, delay=2))
    def _get_file(path):
        data, hdr = get(path, 120)
        if data is None:
            raise OSError(hdr.decode(errors="replace"))
        return data
    try:
        back = retry(lambda: _get_file(tmp), n=5, delay=2)
    except OSError as exc:
        print("安装校验读取失败，未重启：%s" % exc)
        return False
    if hashlib.sha1(back).hexdigest() != want:
        print("安装校验失败，未重启（旧版仍在运行）")
        return False
    print("安装校验 OK")

    def _del_old():
        out = raw("DEL " + old, 20).decode(errors="replace").strip()
        if out.startswith("DEL rc=0x00000000") or "rc=0x00000202" in out:
            return out
        raise OSError(out)
    try:
        retry(_del_old, n=8, delay=2)
    except OSError as exc:
        print("清理旧备份失败，继续：%s" % exc)
    def _mv_old():
        out = raw("MV %s %s" % (dst, old), 30).decode(errors="replace").strip()
        if not out.startswith("MV rc=0x00000000"):
            raise OSError(out)
        return out
    print("备份旧版 :", retry(_mv_old, n=8, delay=2))
    def _mv_new():
        out = raw("MV %s %s" % (tmp, dst), 30).decode(errors="replace").strip()
        if not out.startswith("MV rc=0x00000000"):
            raise OSError(out)
        return out
    print("切换新版 :", retry(_mv_new, n=5, delay=2))
    try:
        back = retry(lambda: _get_file(dst), n=5, delay=2)
    except OSError as exc:
        print("切换校验读取失败，尝试恢复旧版：%s" % exc)
        raw("MV %s %s.keep" % (dst, dst), 30)
        raw("MV %s %s" % (old, dst), 30)
        return False
    if hashlib.sha1(back).hexdigest() != want:
        print("切换校验失败，尝试恢复旧版，未重启")
        raw("MV %s %s.keep" % (dst, dst), 30)
        raw("MV %s %s" % (old, dst), 30)
        return False
    print("切换校验 OK")

    if restart:
        print("重启 :", raw("REBOOT", 10).decode(errors="replace").strip())
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("-o", "--out")
    a = ap.parse_args()

    if a.cmd == "ping":
        print(ping())
    elif a.cmd == "ls":
        print(raw("LS " + a.args[0], 30).decode(errors="replace"))
    elif a.cmd == "get":
        data, hdr = get(a.args[0])
        if data is None:
            print("失败:", hdr.decode(errors="replace"))
            return 1
        if a.out:
            open(a.out, "wb").write(data)
            print("%s ← %d B sha1 %s" % (a.out, len(data), hashlib.sha1(data).hexdigest()))
        else:
            sys.stdout.write(data.decode(errors="replace"))
    elif a.cmd == "put":
        data = open(a.args[1], "rb").read()
        print(put(a.args[0], data).decode(errors="replace").strip())
    elif a.cmd == "cpy":
        print(raw("CPY %s %s" % (a.args[0], a.args[1]), 120).decode(errors="replace").strip())
    elif a.cmd == "del":
        print(raw("DEL " + a.args[0], 20).decode(errors="replace").strip())
    elif a.cmd == "dl":
        cmd = "DL %s %s" % (a.args[0], a.args[1])
        if len(a.args) > 2:
            cmd += " " + a.args[2]
        print(raw(cmd, 1800).decode(errors="replace").strip())
    elif a.cmd == "reboot":
        print(raw("REBOOT", 10).decode(errors="replace").strip())
    elif a.cmd == "deploy":
        ok = deploy(a.args[0])
        if ok:
            p = wait_version(os.environ.get("TSEED_WANT", "PONG"), 150)
            print("回来后 :", p or "未在 120s 内上线，请检查")
        return 0 if ok else 1
    else:
        ap.error("未知命令")
    return 0


if __name__ == "__main__":
    sys.exit(main())
