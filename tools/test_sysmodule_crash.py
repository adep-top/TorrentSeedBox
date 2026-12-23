#!/usr/bin/env python3
"""v45 回归：从 main.c 原样抽取崩溃签名判定 / 本 PID 文件名匹配，用宿主机 mock 验证边界。

这是宿主机 C 边界测试（不依赖设备、不联网）：
  - 含 2168-0002 / 0x4a8 / abort / panic / fatal / crash 的尾部 → 判定为崩溃；
  - 普通心跳日志、空文本 → 不判定为崩溃（避免误报、刷平台事件）；
  - 文件名含本 Program ID（大小写不敏感）→ 匹配自己的转储；其他 TitleID / 空名 → 不匹配。

真机崩溃现场扫描、心跳附带与去重仍需部署 v45 后在受控窗口验证。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "device-agent/sysmodule/source/main.c"
FIX1 = ROOT / "service/tests/fixtures/switch_crash_report.txt"
FIX2 = ROOT / "service/tests/fixtures/sys25_tail.txt"


def _extract(text: str, fn_start: str, fn_end: str) -> str:
    a = text.index(fn_start)
    b = text.index(fn_end, a)
    return text[a:b]


SHIM_HEAD = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>

#define FS_MAX_PATH 0x301
#define CRASH_OWN_PID "010000000000bda2"
typedef int Result;
#define R_FAILED(x) ((x) < 0)
#define R_SUCCEEDED(x) ((x) >= 0)
"""

RUNNER = r"""
static int fails = 0;
#define CHECK_SIG(text, want) do { \
    int got = crashSignature((text), strlen((text))); \
    if (got != (want)) { printf("sig: want=%d got=%d :: %.40s\n", (want), got, (text)); fails++; } \
} while (0)
#define CHECK_NAME(name, want) do { \
    int got = crashNameOwn((name)); \
    if (got != (want)) { printf("name: want=%d got=%d :: %s\n", (want), got, (name)); fails++; } \
} while (0)

int main(void) {
    const char* f1 = FIX1_TEXT;
    const char* f2 = FIX2_TEXT;
    CHECK_SIG(f1, 1);                 /* 完整崩溃报告 2168-0002 / 0x4a8 */
    CHECK_SIG(f2, 1);                 /* sys 日志尾部 abort=0x4a8 */
    CHECK_SIG("heartbeat ok tick=1024", 0);
    CHECK_SIG("", 0);
    CHECK_SIG("PC: 0x0000000000123456 LR: 0x...", 0);

    CHECK_NAME("010000000000bda2_20260101_120000.log", 1);
    CHECK_NAME("010000000000BDA2_20260101_120000.log", 1);
    CHECK_NAME("0100000000000001_x.log", 0);
    CHECK_NAME("", 0);

    if (fails) { printf("FAILED: %d\n", fails); return 1; }
    printf("PASS: crash signature / own-PID name match bounds\n");
    return 0;
}
"""


def _c_text(path: pathlib.Path) -> str:
    data = path.read_text().replace('\\', '\\\\').replace('"', '\\"').replace("\n", "\\n")
    return '"' + data + '"'


def main() -> int:
    text = SRC.read_text()
    block = _extract(text, "static unsigned char lowerc", "static void crashLoadMark")
    csrc = (
        SHIM_HEAD
        + "\n#define FIX1_TEXT " + _c_text(FIX1)
        + "\n#define FIX2_TEXT " + _c_text(FIX2)
        + "\n" + block + "\n" + RUNNER
    )
    with tempfile.TemporaryDirectory(prefix="tsb_crash_") as td:
        src = pathlib.Path(td) / "test_crash.c"
        exe = pathlib.Path(td) / "test_crash"
        src.write_text(csrc)
        cc = pathlib.Path("/usr/bin/cc")
        cmd = [str(cc) if cc.exists() else "cc", "-std=c11", "-O2", "-Wall", "-Wextra",
               str(src), "-o", str(exe)]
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
