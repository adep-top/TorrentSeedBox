#!/usr/bin/env python3
"""v49 回归：真实拾取锚点回包体（L1，docs/17 §L；迁移 035）。

宿主机 C 边界测试（不依赖设备、不联网）：
  - 无锚点时回包体与 v48 逐字节一致（旧平台行为不变）；
  - 只有 picked_at 时只追加 picked_at 键，不出现 poll_gap；
  - 两个都有时按 picked_at → poll_gap 顺序追加，poll_gap=0（忙时立即连拉）合法；
  - 非法/负锚点一律不带字段（宁可不报，也不报假锚点）；
  - 缓冲不足返回 -1，绝不截断 JSON；
  - 源码级顺序：拾取锚点在命令执行之前抓取（不含执行耗时），版本串已是 v49。
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "device-agent/sysmodule/source/main.c"


def _extract(text: str, fn_start: str) -> str:
    start = text.index(fn_start)
    brace = text.index("{", start)
    depth = 0
    for i in range(brace, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise SystemExit(f"{fn_start} 函数体未闭合")


SHIM_HEAD = r"""
#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
"""

RUNNER = r"""
static int fails = 0;
#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL: %s\n", msg); fails++; } } while (0)

int main(void) {
    char buf[512];
    int n;

    /* 1. 无锚点：与 v48 回包体逐字节一致（旧平台兼容的基线）。 */
    n = taskReportBody(buf, sizeof(buf), true, "PING ok", -1, -1, -1);
    CHECK(n > 0, "case1: 长度应 >0");
    CHECK(strcmp(buf, "{\"state\":\"done\",\"result_code\":0,\"result_msg\":\"PING ok\"}") == 0,
          "case1: 无锚点体应与 v48 一致");
    CHECK((int)strlen(buf) == n, "case1: 返回长度应与实际一致");

    /* 2. 只有 picked_at：只多一个键，不出现 poll_gap。 */
    n = taskReportBody(buf, sizeof(buf), true, "ok", 1798132737LL, -1, -1);
    CHECK(strstr(buf, "\"picked_at\":1798132737") != NULL, "case2: 应带 picked_at");
    CHECK(strstr(buf, "poll_gap") == NULL, "case2: 不应带 poll_gap");
    CHECK(strstr(buf, "\"state\":\"done\",\"result_code\":0") != NULL, "case2: 基础字段应保留");

    /* 3. 两个都有：顺序 picked_at → poll_gap；gap=0 合法（忙时回包后立即连拉）。 */
    n = taskReportBody(buf, sizeof(buf), false, "ERR x", 1798132737LL, 0, 1798132740LL);
    CHECK(strstr(buf, "\"picked_at\":1798132737") != NULL, "case3: 应带 picked_at");
    CHECK(strstr(buf, "\"poll_gap\":0") != NULL, "case3: poll_gap=0 应保留");
    CHECK(strstr(buf, "\"state\":\"failed\",\"result_code\":1") != NULL, "case3: 失败态/码应正确");
    const char* pa = strstr(buf, "\"picked_at\"");
    const char* pg = strstr(buf, "\"poll_gap\"");
    CHECK(pa && pg && pa < pg, "case3: picked_at 应在 poll_gap 之前");

    /* 4. 非法锚点（0/负数）：一律不带字段，避免写假数据。 */
    n = taskReportBody(buf, sizeof(buf), true, "ok", 0, 5, 1798132740LL);
    CHECK(strstr(buf, "picked_at") == NULL, "case4: picked_at=0 不应带字段");
    CHECK(strstr(buf, "poll_gap") == NULL, "case4: 锚点缺失时不应带 poll_gap");
    taskReportBody(buf, sizeof(buf), true, "ok", -5, -1, -1);
    CHECK(strstr(buf, "picked_at") == NULL, "case4: 负锚点不应带字段");

    /* 5. 缓冲不足：返回 -1，不截断出半个 JSON。 */
    n = taskReportBody(buf, 16, true, "0123456789", 1798132737LL, 3, 1798132740LL);
    CHECK(n == -1, "case5: 缓冲不足应返回 -1");

    /* 6. 带回包时刻：有 picked_at + device_now、无 poll_gap 时带两个键（时钟校准必需）。 */
    n = taskReportBody(buf, sizeof(buf), true, "ok", 1798132737LL, -1, 1798132753LL);
    CHECK(strstr(buf, "\"picked_at\":1798132737") != NULL, "case6: 应带 picked_at");
    CHECK(strstr(buf, "\"device_now\":1798132753") != NULL, "case6: 应带 device_now");
    CHECK(strstr(buf, "poll_gap") == NULL, "case6: 不应带 poll_gap");
    /* 7. device_now 单独存在但无 picked_at：不写任何锚点字段（避免半真数据）。 */
    n = taskReportBody(buf, sizeof(buf), true, "ok", -1, 4, 1798132753LL);
    CHECK(strstr(buf, "picked_at") == NULL && strstr(buf, "device_now") == NULL,
          "case7: 无 picked_at 时不应带任何锚点键");

    /* 8. 已转义的消息原样透传（不再二次转义）。 */
    n = taskReportBody(buf, sizeof(buf), true, "a\\\"b\\\\c", 1798132737LL, 2, 1798132740LL);
    CHECK(strstr(buf, "\"result_msg\":\"a\\\"b\\\\c\"") != NULL, "case6: 转义消息应原样嵌入");

    if (fails) { printf("FAILED: %d\n", fails); return 1; }
    printf("PASS: v49 report anchor body (backward-compatible picked_at/poll_gap)\n");
    return 0;
}
"""


def main() -> int:
    text = SRC.read_text()

    # 源码级顺序：拾取锚点在命令执行之前（不含执行耗时）。
    picked_idx = text.index('logf_("task: picked #%d at=%lld gap=%lld"')
    run_idx = text.index("runTaskLocal(cmd, g_task_resp, sizeof(g_task_resp));")
    assert picked_idx < run_idx, "v49: 拾取锚点必须在命令执行之前抓取"
    # 旧平台兼容：回包体只在 picked_at/poll_gap 有值时追加键。
    assert "g_task_picked_at = -1;" in text, "v49: 缺少锚点复位"
    # 版本串已切 v49（固件标识、PONG、UA、启动日志）。
    assert '\\"firmware\\":\\"v49\\"' in text, "v49: firmware 标识未切"
    assert "PONG v49 sd=" in text, "v49: PONG 版本未切"
    assert 'tseed-sys/v49' in text, "v49: UA 版本未切"
    assert 'tseed-sys v49 boot' in text, "v49: 启动日志版本未切"
    assert re.search(r'\\"firmware\\":\\"v48\\"', text) is None, "v49: 残留 v48 firmware 标识"

    fn = _extract(text, "static int taskReportBody(")
    csrc = SHIM_HEAD + "\n" + fn + "\n" + RUNNER
    with tempfile.TemporaryDirectory(prefix="tsb_v49_anchor_") as td:
        src = pathlib.Path(td) / "test_v49_anchor.c"
        exe = pathlib.Path(td) / "test_v49_anchor"
        src.write_text(csrc)
        cc = pathlib.Path("/usr/bin/cc")
        cmd = [str(cc) if cc.exists() else "cc", "-std=c11", "-O2", "-Wall", "-Wextra", str(src), "-o", str(exe)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stdout)
            print(r.stderr, file=sys.stderr)
            return 1
        if r.stderr.strip():
            print("compiler warnings:\n" + r.stderr.strip(), file=sys.stderr)
            return 1
        run = subprocess.run([str(exe)], capture_output=True, text=True)
        print(run.stdout.strip())
        if run.returncode != 0:
            print(run.stderr, file=sys.stderr)
            return run.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
