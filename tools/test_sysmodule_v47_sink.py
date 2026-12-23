#!/usr/bin/env python3
"""v47 回归：从 main.c 原样抽取任务回包捕获发送函数，宿主 C 验证缓冲边界与污染隔离。

这是宿主机 C 边界测试（不依赖设备、不联网）：
  - 捕获关闭时，进程内任务回包走 socket 兜底，不进捕获缓冲；
  - 捕获开启时，c < 0 回包逐条追加进静态捕获缓冲，NUL 收尾，长度如实；
  - 到达 64 KiB 上限后停止追加：缓冲不越界、末字节保持 NUL，超出字节不落缓冲；
  - c >= 0 的普通 8099 连接即使捕获开启也不进缓冲（并发 PONG/查询不混入任务回包）。

真机全量 APP LIST 完整性仍需部署 v47 后在受控窗口验证；本文件只做源码级边界断言。
"""
from __future__ import annotations

import pathlib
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
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stddef.h>

#define DISP_SINK_CAP (64 * 1024)
static char g_disp_sink[DISP_SINK_CAP];
static size_t g_disp_sink_len = 0;
static volatile int g_disp_capture = 0;

static size_t g_send_calls = 0;
static long g_send_last = 0;

/* 桩掉 libc send：记录是否直写 socket，不真正发包。 */
static int send(int c, const void* p, size_t n, int flags) {
    (void)c; (void)p; (void)flags;
    g_send_calls++;
    g_send_last = (long)n;
    return (int)n;
}

static void sink_reset(void) {
    g_disp_sink[0] = 0;
    g_disp_sink_len = 0;
}
"""

RUNNER = r"""
static int fails = 0;
#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL: %s\n", msg); fails++; } } while (0)

int main(void) {
    /* 1. 捕获关闭：c < 0 回包直写 socket，捕获缓冲保持空。 */
    g_disp_capture = 0;
    sink_reset();
    tseed_send(-1, "hello", 5);
    CHECK(g_send_calls == 1, "case1: 关闭捕获时应走 socket");
    CHECK(g_disp_sink_len == 0, "case1: 缓冲不应捕获");
    CHECK(g_disp_sink[0] == 0, "case1: 缓冲首字节应 NUL");

    /* 2. 捕获开启：c < 0 回包逐条追加，NUL 收尾，长度如实。 */
    g_disp_capture = 1;
    sink_reset();
    const char* line1 = "A 0100000000000000 v=1 st=sd type=80\n";
    const char* line2 = "A 01179e9b38a60000 v=0 st=sd type=80\n";
    tseed_send(-1, line1, (long)strlen(line1));
    tseed_send(-1, line2, (long)strlen(line2));
    CHECK(g_disp_sink_len == strlen(line1) + strlen(line2), "case2: 追加长度不符");
    CHECK(g_disp_sink[g_disp_sink_len] == 0, "case2: 末字节应 NUL");
    CHECK(strstr(g_disp_sink, "01179e9b38a60000") != NULL, "case2: 第二条未进缓冲");
    CHECK(g_send_calls == 1, "case2: 捕获期间不得直写 socket");

    /* 3. 边界：超过 64 KiB 后停止追加，缓冲不越界、末字节保持 NUL。 */
    sink_reset();
    size_t chunk = 4096;
    char block[4096];
    memset(block, 'x', chunk);
    for (int i = 0; i < 20; i++) {  /* 20 × 4 KiB = 80 KiB，超过 64 KiB 上限 */
        tseed_send(-1, block, (long)chunk);
    }
    CHECK(g_disp_sink_len == DISP_SINK_CAP - 1, "case3: 长度应钳到 cap-1");
    CHECK(g_disp_sink[DISP_SINK_CAP - 1] == 0, "case3: 末字节必须保持 NUL");
    CHECK(g_disp_sink[g_disp_sink_len] == 0, "case3: 收尾字节 NUL");
    /* 超出部分不得写进缓冲：最后一个可写槽位仍是填充字符，其后即为 NUL */
    CHECK(g_disp_sink[DISP_SINK_CAP - 2] == 'x', "case3: 末前字节被污染");

    /* 4. c >= 0：普通 8099 连接即使捕获开启也不进缓冲（隔离并发 PONG/查询）。 */
    sink_reset();
    tseed_send(5, "PONG v47 sd=1 tls=on\n", 22);
    CHECK(g_disp_sink_len == 0, "case4: c>=0 不得进捕获缓冲");
    CHECK(g_send_calls >= 2, "case4: c>=0 应直写 socket");

    if (fails) { printf("FAILED: %d\n", fails); return 1; }
    printf("PASS: v47 sink capture boundary / pollution isolation\n");
    return 0;
}
"""


def main() -> int:
    text = SRC.read_text()
    sender = _extract(text, "void tseed_send(int c, const char* p, long n) {")
    csrc = SHIM_HEAD + "\n" + sender + "\n" + RUNNER
    with tempfile.TemporaryDirectory(prefix="tsb_v47_sink_") as td:
        src = pathlib.Path(td) / "test_v47_sink.c"
        exe = pathlib.Path(td) / "test_v47_sink"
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
