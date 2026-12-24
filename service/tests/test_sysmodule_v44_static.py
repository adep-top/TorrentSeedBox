"""E3 静态回归：安全 RMDIR 边界、v48 版本串与任务通道长轮询/退避、v47 回包缓冲扩容、v46 热重载埋点、v45 崩溃上报、D31/D32 不回归；本地产物哈希核对（存在时）。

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


def test_sysmodule_version_bumped_to_v48() -> None:
    text = MAIN.read_text()
    assert "PONG v48 sd=" in text
    assert text.count('\\"firmware\\":\\"v48\\"') == 3
    assert "tseed-sys/v48" in text
    assert "==== tseed-sys v48 boot ====" in text
    # 功能串不得残留旧版（历史注释里的 v43/v44/v45/v46/v47 描述除外）
    assert "PONG v47" not in text
    assert '\\"firmware\\":\\"v47\\"' not in text
    assert "tseed-sys/v47" not in text
    assert "PONG v46" not in text
    assert '\\"firmware\\":\\"v46\\"' not in text
    assert "tseed-sys/v46" not in text
    assert "PONG v45" not in text
    assert '\\"firmware\\":\\"v45\\"' not in text
    assert "tseed-sys/v45" not in text
    assert "PONG v44" not in text
    assert '\\"firmware\\":\\"v44\\"' not in text
    assert "PONG v43" not in text
    assert '\\"firmware\\":\\"v43\\"' not in text


def test_v48_task_channel_long_poll_and_backoff() -> None:
    """H1（docs/17 §H）：任务通道长轮询 + 退避收紧的源码静态断言。"""
    text = MAIN.read_text()
    # 任务请求带 wait 长轮询参数；总超时大于 wait
    assert "/api/devices/me/tasks?wait=" in text
    assert "#define TASK_LONGPOLL_WAIT 18u" in text
    # 空闲退避收紧：base 2s / cap 10s（旧 v47 base 4 / cap 60 不得残留在宏定义里）
    assert "#define TASK_POLL_BASE 2u" in text
    assert "#define TASK_POLL_CAP 10u" in text
    assert "#define TASK_POLL_BASE 4u" not in text
    assert "#define TASK_POLL_CAP 60u" not in text
    # 退避纯函数存在，忙时立即连拉
    assert "static u32 taskNextInterval(bool busy, bool activity, u32 prev)" in text


def test_v47_response_buffers_expanded() -> None:
    """v47：任务回包捕获缓冲与任务结果缓冲扩到 64 KiB，平台落库上限同步到 64 KiB。

    回归点：旧 8192 B 捕获缓冲在全量 APP LIST 枚举中途截断（任务 #56 回包 len=8191）。
    缓冲必须是静态全局 BSS，不能落到 poll/worker 线程栈上；捕获仍只认进程内 c < 0。
    """
    text = MAIN.read_text()
    assert "#define DISP_SINK_CAP (64 * 1024)" in text
    assert "static char g_disp_sink[DISP_SINK_CAP];" in text
    assert "#define TASK_RESP_CAP (64 * 1024)" in text
    assert "static char g_task_resp[TASK_RESP_CAP];" in text
    # 旧的小缓冲容量不得残留在全局定义里
    assert "static char g_disp_sink[8192];" not in text
    assert "static char g_task_resp[16384];" not in text
    # 捕获逻辑仍只收集进程内任务（c < 0），并发 PONG/8099 查询不得混入
    assert "if (c < 0 && g_disp_capture)" in text

    devices = DEVICES.read_text()
    assert "_MAX_RESULT_MSG = 65536" in devices
    # 平台落库上限不得回到旧的 12000
    assert "_MAX_RESULT_MSG = 12000" not in devices


def test_v46_hot_reload_instrumentation_present() -> None:
    """D49：remote.conf 热重载——暂存解析、锁内原子切换、401 触发重读、周期变更检测。"""
    text = MAIN.read_text()
    # 配置结构体 + 锁 + 快照/切换/重读纯函数
    for needle in ("typedef struct", "RemoteConf", "g_conf_mtx", "confParseText",
                   "confMaybeReload", "confSnapshot", "confApplyStaged", "confNoteUnauthorized",
                   "g_conf_reload_req", "REMOTE_CONF_PATH"):
        assert needle in text, f"缺少热重载埋点：{needle}"
    # 变更检测：大小 / mtime / sha256 缓存；401 强制重读
    for needle in ("g_conf_file_size", "g_conf_file_mtime", "g_conf_file_hash",
                   "fsFsGetFileTimeStampRaw", "sha256Hex"):
        assert needle in text, f"缺少变更检测：{needle}"
    # 解析/读取失败必须保留旧配置：重读路径不得直接覆盖全局 token/url
    assert "confParseText(buf, &staged)" in text
    # 旧的启动期一次性缓存全局变量已移除，不得再出现直写 g_device_token/g_platform_url
    assert "g_platform_url" not in text
    assert "g_device_token" not in text
    # 心跳/任务/传输四类出站请求都走快照与 401 标记
    assert text.count("confSnapshot(&c)") >= 4
    assert text.count("confNoteUnauthorized(code)") >= 4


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
