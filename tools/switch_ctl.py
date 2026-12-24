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
  switch_ctl.py backup                    # 拉取当前 exefs.nsp 到本地备份目录并记清单
  switch_ctl.py preflight [--expect v43] [--nsp FILE]   # 只读核对基线版本/候选产物
  switch_ctl.py deploy /tmp/syX.nsp       # 备份基线 → 上传校验 → 写入 contents → 重启一次
  switch_ctl.py rollback /tmp/syX.nsp [--want v43]     # 显式回滚到保留产物（不自动关机）

环境变量 TSEED_HOST（默认 10.0.99.229）、TSEED_PORT（默认 8099）。

⚠️ 升级/回滚纪律（E3）：
  - deploy 前必须先 `backup` 记录当前版本与哈希；回滚只走保留的 v43/v41 产物；
  - 升级失败或 8099 未恢复：先等待重试，不二次重启，更不自动关机；
  - 本脚本不含任何关机动作；`PWR OFF` 不在升级链路里。
"""
import argparse
import hashlib
import json
import os
import re
import socket
import sys
import time
from datetime import datetime, timezone

HOST = os.environ.get("TSEED_HOST", "10.0.99.229")
PORT = int(os.environ.get("TSEED_PORT", "8099"))
CONTENT_DIR = "/atmosphere/contents/010000000000bda2"
DEVICE_EXEFS = CONTENT_DIR + "/exefs.nsp"

# 本地备份/审计目录：仓库根 / device-agent/sysmodule/backups
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUP_DIR = os.path.join(_REPO_ROOT, "device-agent", "sysmodule", "backups")
MANIFEST_PATH = os.path.join(BACKUP_DIR, "manifest.jsonl")
AUDIT_PATH = os.path.join(BACKUP_DIR, "audit.jsonl")

# 保留回滚产物（相对 sysmodule 目录），供 rollback 与文档核对。
ROLLBACK_ARTIFACTS = {
    "v47": "tseed-sys-v47.nsp",
    "v46": "tseed-sys-v46.nsp",
    "v43": "tseed-sys-v43.nsp",
    "v41": "tseed-sys-v41.nsp",
}
SYS_DIR = os.path.join(_REPO_ROOT, "device-agent", "sysmodule")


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


def _audit(action, result, **detail):
    """追加本地审计 JSONL；不回显 token/URL。失败不阻断主流程。"""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "host": HOST,
        "action": action,
        "result": result,
        **detail,
    }
    try:
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        print("审计写入失败：%s" % exc)


def ping_firmware():
    """解析 PING 回包里的固件版本串（v43/v44/…）；离线/不可达/格式不符返回 None。"""
    try:
        p = ping()
    except OSError:
        return None
    m = re.search(r"PONG\s+(v\d+)", p)
    return m.group(1) if m else None


def backup_current():
    """拉取设备当前 exefs.nsp 到本地备份目录，记清单（版本/大小/sha256）。

    返回 dict 记录；设备离线或读取失败时 result 写明原因，不改动设备任何文件。
    """
    os.makedirs(BACKUP_DIR, exist_ok=True)
    firmware = ping_firmware()
    if firmware is None:
        rec = {"host": HOST, "firmware": None, "result": "offline_or_unreachable"}
        _audit("backup", "failed", host=HOST, firmware=None)
        return rec
    data, hdr = get(DEVICE_EXEFS, 120)
    if data is None:
        rec = {"host": HOST, "firmware": firmware, "result": "read_failed",
               "header": hdr.decode(errors="replace") if hdr else ""}
        _audit("backup", "failed", host=HOST, firmware=firmware,
               header=rec["header"])
        return rec
    sha256 = hashlib.sha256(data).hexdigest()
    sha1 = hashlib.sha1(data).hexdigest()
    name = "%s-%s-%s.nsp" % (HOST.replace(".", "-"), firmware, sha256[:12])
    path = os.path.join(BACKUP_DIR, name)
    with open(path, "wb") as f:
        f.write(data)
    rec = {
        "host": HOST,
        "firmware": firmware,
        "size": len(data),
        "sha256": sha256,
        "sha1": sha1,
        "path": path,
        "result": "ok",
    }
    with open(MANIFEST_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    _audit("backup", "ok", firmware=firmware, size=len(data), sha256=sha256)
    return rec


def verify_local_nsp(path):
    """读取本地 NSP，返回 (size, sha256)；不存在/不可读抛异常。"""
    data = open(path, "rb").read()
    return len(data), hashlib.sha256(data).hexdigest()


def rollback_nsp_path(version):
    """按版本号取保留回滚产物的本地绝对路径；找不到返回 None。"""
    name = ROLLBACK_ARTIFACTS.get(version)
    if not name:
        return None
    p = os.path.join(SYS_DIR, name)
    return p if os.path.isfile(p) else None


def verify_pong(pong, expect_fw=None):
    """核对重启后 PONG 字段：固件版本、sd=1、tls=on。返回 (ok, 字段 dict, 原因)。"""
    fields: dict[str, str] = {}
    if not pong:
        return False, fields, "no_pong"
    m = re.search(r"PONG\s+(v\d+)", pong)
    fw = m.group(1) if m else ""
    fields["firmware"] = fw
    msd = re.search(r"\bsd=(\d+)", pong)
    fields["sd"] = msd.group(1) if msd else ""
    mtls = re.search(r"\btls=(\S+)", pong)
    fields["tls"] = mtls.group(1) if mtls else ""
    if expect_fw and fw != expect_fw:
        return False, fields, "firmware_mismatch:%s!=%s" % (fw, expect_fw)
    if fields["sd"] != "1":
        return False, fields, "sd_not_mounted"
    if fields["tls"] != "on":
        return False, fields, "tls_not_on"
    return True, fields, "ok"


def _install_local(data, label):
    """暂存 → 校验 → CPY 到 contents → 校验 → 原子切换。不重启。

    只做 CPY 而不是直接覆盖运行中的 exefs.nsp：CPY 失败时现场文件保持不变，
    模块不会因为半个文件而彻底起不来。切换校验失败会尝试把旧版切回。
    """
    want = hashlib.sha1(data).hexdigest()
    print("本地 [%s] : %d B  sha1 %s" % (label, len(data), want))
    stage = "/switch/agent/%s" % os.path.basename(label)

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
    return True


def _post_action(action, local, want, restart):
    """备份基线 → 安装 → （可选）重启一次并等待目标版本。统一审计。"""
    baseline = backup_current()
    if baseline["result"] != "ok":
        print("基线备份未完成（%s），中止，未改动设备" % baseline["result"])
        _audit(action, "aborted", reason="backup_failed", baseline=baseline)
        return False
    data = open(local, "rb").read()
    size, sha256 = len(data), hashlib.sha256(data).hexdigest()
    ok = _install_local(data, os.path.basename(local))
    if not ok:
        _audit(action, "failed", reason="install_verify", size=size, sha256=sha256,
               baseline_firmware=baseline.get("firmware"))
        return False
    if restart:
        print("重启 :", raw("REBOOT", 10).decode(errors="replace").strip())
        p = wait_version(want or "PONG", 150)
        if not p:
            _audit(action, "unrecovered", reason="timeout_wait_version", want=want,
                   size=size, sha256=sha256, baseline_firmware=baseline.get("firmware"))
            print("未在 150s 内上线：先等待重试，不要二次重启，更不要自动关机。")
            return False
        ok_pong, fields, reason = verify_pong(p, expect_fw=want)
        if not ok_pong:
            _audit(action, "unrecovered", reason=reason, want=want, fields=fields,
                   size=size, sha256=sha256, baseline_firmware=baseline.get("firmware"))
            print("PONG 核对未通过：%s（字段 %s）；不要二次重启，按回滚步骤处理。" % (reason, fields))
            return False
        _audit(action, "ok", want=want, fields=fields, size=size, sha256=sha256,
               baseline_firmware=baseline.get("firmware"))
        print("回来后 :", p)
        print("字段核对 :", fields)
    else:
        _audit(action, "installed_no_reboot", size=size, sha256=sha256,
               baseline_firmware=baseline.get("firmware"))
    return True


def deploy(local, want=None, restart=True):
    """升级：先备份当前基线，再上传/校验/切换，重启一次并等待目标版本。"""
    return _post_action("deploy", local, want, restart)


def rollback(local, want=None, restart=True):
    """显式回滚：先备份现场（取证），再切回保留产物；不自动关机。"""
    return _post_action("rollback", local, want, restart)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("-o", "--out")
    ap.add_argument("--expect", help="preflight 期望基线版本（如 v43）")
    ap.add_argument("--want", help="deploy/rollback 后期望 PONG 版本（如 v44/v43）")
    ap.add_argument("--nsp", help="preflight 核对的本地 NSP")
    ap.add_argument("--no-reboot", action="store_true", help="只安装不重启（调试用）")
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
    elif a.cmd == "backup":
        rec = backup_current()
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0 if rec["result"] == "ok" else 1
    elif a.cmd == "preflight":
        firmware = ping_firmware()
        print("设备基线 :", firmware or "离线/不可达")
        if a.expect and firmware != a.expect:
            print("基线版本不符：期望 %s，实际 %s" % (a.expect, firmware))
            return 1
        if a.nsp:
            try:
                size, sha256 = verify_local_nsp(a.nsp)
                print("候选产物 : %s  %d B  sha256 %s" % (a.nsp, size, sha256))
            except OSError as exc:
                print("候选产物读取失败：%s" % exc)
                return 1
        if firmware is None:
            return 1
        print("preflight OK")
        return 0
    elif a.cmd == "deploy":
        ok = deploy(a.args[0], want=a.want, restart=not a.no_reboot)
        return 0 if ok else 1
    elif a.cmd == "rollback":
        target = a.args[0]
        if target in ROLLBACK_ARTIFACTS:
            name = ROLLBACK_ARTIFACTS[target]
            target = rollback_nsp_path(target)
            if not target:
                print("保留产物缺失：%s" % name)
                return 1
        ok = rollback(target, want=a.want, restart=not a.no_reboot)
        return 0 if ok else 1
    else:
        ap.error("未知命令")
    return 0


if __name__ == "__main__":
    sys.exit(main())
