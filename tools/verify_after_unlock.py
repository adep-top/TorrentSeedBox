#!/usr/bin/env python3
"""解锁后真机验证清单（D24 固化）。

把设备解锁/上线后需要跑的检查串成一条命令：

  1. PING 版本与 SD 挂载状态（版本串、sd=1、sdfree/sdtotal）；
  2. 读回历史存档探针 `/switch/agent/shot_probe.txt`（五条 rc 文本；探针未运行时给出明确提示，不算失败）；
  3. 复拉 100 MiB `bigdown.bin` 并校验 sha256（基准哈希见环境变量，缺省为 r58 真机闭环值）；
  4. 小文件上传/下载回归：写探针文件 → 读回比对 → 清理；
  5. 打印 D4 自动关机人工步骤清单（**本脚本绝不触发关机/重启/PWR OFF**）。

设备离线/不可达时：打印清晰指引并以退出码 2 结束，不抛栈、不崩溃。

环境变量：
  TSEED_HOST              设备内网 IP（默认 10.0.99.229，示例值）
  TSEED_PORT              8099（默认 8099）
  TSEED_EXPECT_VERSION     期望版本串（默认 v40）
  TSEED_BIGDOWN_PATH       大文件路径（默认 /switch/agent/bigdown.bin）
  TSEED_BIGDOWN_SHA256     大文件基准 sha256（缺省为 r58 真机闭环值）
  TSEED_PROBE_PATH         历史探针路径（默认 /switch/agent/shot_probe.txt）

退出码：0 全部通过/仅提示；2 设备不可达；3 存在检查失败。
"""
from __future__ import annotations

import hashlib
import os
import socket
import sys
import time

HOST = os.environ.get("TSEED_HOST", "10.0.99.229")
PORT = int(os.environ.get("TSEED_PORT", "8099"))
EXPECT_VERSION = os.environ.get("TSEED_EXPECT_VERSION", "v40")
BIGDOWN_PATH = os.environ.get("TSEED_BIGDOWN_PATH", "/switch/agent/bigdown.bin")
BIGDOWN_SHA256 = os.environ.get(
    "TSEED_BIGDOWN_SHA256",
    "7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb",
)
BIGDOWN_SIZE = 104857600  # 100 MiB
PROBE_PATH = os.environ.get("TSEED_PROBE_PATH", "/switch/agent/shot_probe.txt")
ROUNDTRIP_PATH = "/switch/agent/tsb-after-unlock-probe.txt"

READ_TIMEOUT = 60
BIGDOWN_TIMEOUT = 600


def _connect(timeout: int) -> socket.socket:
    s = socket.socket()
    s.settimeout(timeout)
    s.connect((HOST, PORT))
    return s


def _recv_all(s: socket.socket, timeout: int) -> bytes:
    s.settimeout(timeout)
    buf = b""
    while True:
        try:
            chunk = s.recv(65536)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
    return buf


def _ping() -> str:
    s = _connect(READ_TIMEOUT)
    s.sendall(b"PING\n")
    try:
        return _recv_all(s, READ_TIMEOUT).decode(errors="replace").strip()
    finally:
        s.close()


def _get(path: str) -> tuple[bytes, str]:
    s = _connect(READ_TIMEOUT)
    s.sendall(f"GET {path}\n".encode())
    try:
        buf = _recv_all(s, BIGDOWN_TIMEOUT if path == BIGDOWN_PATH else READ_TIMEOUT)
    finally:
        s.close()
    if not buf:
        return b"", "ERR empty"
    head, _, body = buf.partition(b"\n")
    header = head.decode(errors="replace").strip()
    if not header.startswith("OK"):
        return b"", header
    return body, header


def _put(path: str, data: bytes) -> str:
    s = _connect(READ_TIMEOUT)
    s.sendall(f"PUT {path} {len(data)}\n".encode())
    sent = 0
    while sent < len(data):
        sent += s.send(data[sent:sent + 16384])
    try:
        return _recv_all(s, READ_TIMEOUT).decode(errors="replace").strip()
    finally:
        s.close()


def _delete(path: str) -> str:
    s = _connect(READ_TIMEOUT)
    s.sendall(f"DEL {path}\n".encode())
    try:
        return _recv_all(s, READ_TIMEOUT).decode(errors="replace").strip()
    finally:
        s.close()


def _parse_pong(pong: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for token in pong.split():
        if "=" in token:
            key, value = token.split("=", 1)
            fields[key] = value
    return fields


def main() -> int:
    failures: list[str] = []
    notes: list[str] = []

    print(f"== TorrentSeedBox 解锁后真机验证 ==")
    print(f"目标：{HOST}:{PORT}  期望版本：{EXPECT_VERSION}")
    print()

    # 1) PING 版本 / SD 状态
    try:
        pong = _ping()
    except (OSError, socket.timeout) as exc:
        print("✗ 设备不可达（离线/休眠/内网不通）：")
        print(f"  {type(exc).__name__}: {exc}")
        print()
        print("处理建议：")
        print("  1. 在 Switch 上解除休眠、进入相册 → hbmenu，确认 sysmodule 已在运行；")
        print("  2. 确认本机与 Switch 处于同一内网、IP 可互通（TSEED_HOST 可覆盖）；")
        print("  3. 连通后重跑本脚本；本脚本不会执行关机或重启。")
        return 2

    fields = _parse_pong(pong)
    version_ok = EXPECT_VERSION in pong
    sd_mounted = fields.get("sd") == "1"
    print(f"[1] PING：{pong}")
    if version_ok:
        print(f"    ✓ 版本串匹配 {EXPECT_VERSION}")
    else:
        failures.append("PING 版本串与期望不一致")
        print(f"    ✗ 版本串未包含 {EXPECT_VERSION}")
    if sd_mounted:
        print(f"    ✓ SD 已挂载（free={fields.get('sdfree')} total={fields.get('sdtotal')}）")
    else:
        notes.append("SD 未挂载（sd!=1），大文件/写盘检查可能失败")
        print("    ! SD 未挂载，请先检查 SD 卡与 sysmodule 启动状态")
    print()

    # 2) 历史存档探针读回（shot_probe.txt 五条 rc）
    probe_body, probe_header = _get(PROBE_PATH)
    if probe_header.startswith("OK"):
        print(f"[2] 历史探针 {PROBE_PATH} 读回：")
        for line in probe_body.decode(errors="replace").splitlines():
            if line.strip():
                print(f"    {line}")
        notes.append("shot_probe.txt 五条 rc 已读回，按 docs/13 D19 / docs/15 核对回填")
    else:
        print(f"[2] 历史探针 {PROBE_PATH}：{probe_header}")
        notes.append("探针文件不存在/未运行（ERR open 0x00000202）：需在 hbmenu 手动运行 sshots.nro 后再读回，不算本轮失败")
    print()

    # 3) 复拉 bigdown.bin 校验 sha256
    if sd_mounted:
        big_body, big_header = _get(BIGDOWN_PATH)
        if big_header.startswith("OK"):
            digest = hashlib.sha256(big_body).hexdigest()
            size_ok = len(big_body) == BIGDOWN_SIZE
            digest_ok = digest == BIGDOWN_SHA256
            print(f"[3] 大文件 {BIGDOWN_PATH}：{len(big_body)} B")
            print(f"    sha256 {digest}")
            if size_ok and digest_ok:
                print("    ✓ 大小与基准 sha256 一致")
            else:
                failures.append("bigdown.bin 大小或 sha256 与基准不一致")
                if not size_ok:
                    print(f"    ✗ 大小不符：期望 {BIGDOWN_SIZE} B")
                if not digest_ok:
                    print(f"    ✗ 哈希不符：基准 {BIGDOWN_SHA256}")
        else:
            failures.append(f"bigdown.bin 读回失败：{big_header}")
            print(f"[3] 大文件 {BIGDOWN_PATH} 读回失败：{big_header}")
    else:
        notes.append("SD 未挂载，跳过 bigdown.bin 复拉校验")
        print("[3] SD 未挂载，跳过大文件复拉校验")
    print()

    # 4) 小文件上传/下载回归
    probe_nonce = f"tsb-after-unlock-probe-{int(time.time())}".encode()
    roundtrip = probe_nonce + b"\n" + hashlib.sha256(probe_nonce).hexdigest().encode()
    put_resp = _put(ROUNDTRIP_PATH, roundtrip)
    if put_resp.startswith("OK"):
        back, back_header = _get(ROUNDTRIP_PATH)
        if back_header.startswith("OK") and back == roundtrip:
            print(f"[4] 小文件回归：上传 {ROUNDTRIP_PATH} 读回比对一致 ✓")
        else:
            failures.append("小文件上传后读回内容不一致")
            print(f"[4] 小文件回归读回失败：{back_header}")
        del_resp = _delete(ROUNDTRIP_PATH)
        if not del_resp.startswith("DEL rc=0x00000000"):
            notes.append(f"探针文件清理返回非零：{del_resp}")
    else:
        failures.append(f"小文件上传失败：{put_resp}")
        print(f"[4] 小文件上传失败：{put_resp}")
    print()

    # 5) D4 自动关机人工步骤清单（脚本不代执行）
    print("[5] D4 自动关机 —— 人工步骤清单（本脚本不触发关机/重启）：")
    print("    · 自动关机策略在平台「设置」中维护；脚本不会代点开关、不代下发关机任务；")
    print("    · 如需手动关机，到设备控制台对应操作，不要通过本脚本发送 PWR OFF / REBOOT；")
    print("    · 关机前后各记录一次 PING：boot=/up_s= 变化可用于确认真重启（口径见 docs/13 D22）；")
    print("    · 危险动作（关机/重启/删除/卸载/格式化）必须二次确认并留审计日志。")
    print()

    for note in notes:
        print(f"提示：{note}")
    if failures:
        print()
        print(f"结果：{len(failures)} 项失败：")
        for item in failures:
            print(f"  ✗ {item}")
        return 3
    print("结果：全部检查通过（含历史探针读回提示）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
