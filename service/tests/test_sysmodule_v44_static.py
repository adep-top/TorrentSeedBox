"""E3 静态回归：安全 RMDIR 边界、v45 版本串与崩溃上报埋点、D31/D32 不回归；本地产物哈希核对（存在时）。

真机 RMDIR 与升级回滚需主代理授权后部署验证；本文件只做源码级静态断言。
"""
from __future__ import annotations

import hashlib
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN = ROOT / "device-agent/sysmodule/source/main.c"
DEVICES = ROOT / "service/app/devices.py"
MANIFEST = ROOT / "device-agent/sysmodule/backups/artifact-manifest.json"


def _treewalk_body(text: str) -> str:
    start = text.index("static int treeWalk(")
    brace = text.index("{", start)
    depth = 0
    for i in range(brace, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise AssertionError("treeWalk 未闭合")


def test_rmdir_scope_and_escape_guards_present() -> None:
    text = MAIN.read_text()
    # 命令分派已注册 RMDIR
    assert '!strncmp(cmd, "RMDIR ", 6)' in text
    # 路径白名单前缀 /switch/agent/
    assert 'AGENT_DIR_PREFIX "/switch/agent/"' in text
    # 拒绝根目录、范围外、`..`、`.`、反斜杠、空段
    for needle in ("path_scope", "path_escape", "path_empty", "path_long"):
        assert needle in text
    assert 'strncmp(path + seg, "..", 2)' in text
    assert 'path[seg] == \'.\'' in text
    assert 'memchr(path + seg, \'\\\\\'' in text
    # 必须先判目录类型、枚举为空才删；文件拒绝、非空拒绝；不递归删除
    assert "fsFsGetEntryType" in text
    assert "FsDirEntryType_Dir" in text
    assert "RMDIR ERR notdir" in text
    assert "RMDIR ERR nonempty" in text
    assert "fsFsDeleteDirectory" in text
    assert "Recursively" not in text


def test_sysmodule_version_bumped_to_v45() -> None:
    text = MAIN.read_text()
    assert "PONG v45 sd=" in text
    assert '\\"firmware\\":\\"v45\\"' in text
    assert "tseed-sys/v45" in text
    assert "==== tseed-sys v45 boot ====" in text
    # 功能串不得残留旧版（历史注释里的 v43/v44 描述除外）
    assert "PONG v44" not in text
    assert '\\"firmware\\":\\"v44\\"' not in text
    assert "PONG v43" not in text
    assert '\\"firmware\\":\\"v43\\"' not in text


def test_v45_crash_report_instrumentation_present() -> None:
    text = MAIN.read_text()
    # v45：本 PID 崩溃转储扫描、限长头部、SD 标记去重、心跳附带、送达后清待上报
    for needle in ("CRASH_DUMP_DIR", "crashScanNext", "crashSignature", "crashNameOwn",
                   "crashSaveMark", "g_crash_have", "sysmodule_dump",
                   "CRASH_MAX_BYTES"):
        assert needle in text
    # 崩溃上报不得在主循环/心跳里放大栈：待上报缓冲为静态全局，不在栈上申请大数组
    assert "char g_crash_text[CRASH_MAX_BYTES + 1];" in text
    assert "char crash_text[CRASH_MAX_BYTES" not in text


def test_d31_d32_non_regression() -> None:
    text = MAIN.read_text()
    body = _treewalk_body(text)
    # D32：treeWalk 仍走堆上 subs，不得在递归栈帧放大数组
    assert "char subs[" not in body
    assert "malloc(" in body and "free(subs)" in body
    # D31：平台侧 done 回包结构校验仍在（防并发查询污染误记成功）
    devices = DEVICES.read_text()
    for needle in ("_INSTALL_RC_RE", "_PONG_RESPONSE_RE", "_ERR_RESPONSE_RE"):
        assert needle in devices


def test_local_artifact_hashes_match_manifest() -> None:
    if not MANIFEST.exists():
        return  # 产物未在本机生成时跳过哈希核对
    manifest = json.loads(MANIFEST.read_text())
    for version, entry in manifest.items():
        path = MANIFEST.parent / entry["file"]
        if not path.exists():
            continue
        data = path.read_bytes()
        assert len(data) == entry["size"], f"{version} 大小不符"
        digest = hashlib.sha256(data).hexdigest()
        assert digest == entry["sha256"], f"{version} sha256 不符"
