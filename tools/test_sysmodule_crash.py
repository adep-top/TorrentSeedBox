#!/usr/bin/env python3
"""v45 回归：从 main.c 原样抽取崩溃签名判定 / 本 PID 文件名匹配，用宿主机 mock 验证边界。

这是宿主机 C 边界测试（不依赖设备、不联网）：
  - 含 2168-0002 / 0x4a8 / abort / panic / fatal / crash 的尾部 → 判定为崩溃；
  - 普通心跳日志、空文本 → 不判定为崩溃（避免误报、刷平台事件）；
  - 文件名含本 Program ID（大小写不敏感）→ 匹配自己的转储；其他 TitleID / 空名 → 不匹配。

真机崩溃现场扫描、心跳附带与去重仍需部署 v45 后在受控窗口验证。
"""
from __future__ import annotations

import json
import pathlib
import re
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
#define CHECK_MARK(list, name, want) do { \
    int got = crashMarkContains((list), (name)); \
    if (got != (want)) { printf("mark: want=%d got=%d :: list=%.40s name=%s\n", (want), got, (list), (name)); fails++; } \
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

    /* D41 build#4：已上报清单（换行分隔）匹配；CRLF / 空白容忍，空清单不命中。 */
    CHECK_MARK("a.log\nb.log", "b.log", 1);
    CHECK_MARK("a.log\r\nb.log", "a.log", 1);
    CHECK_MARK("a.log\nb.log", "c.log", 0);
    CHECK_MARK("", "a.log", 0);
    CHECK_MARK("a.log", "", 0);

    /* 清单追加：空清单 → 仅该名；已存在 → 原样保留；其他名 → 换行追加。 */
    char out[FS_MAX_PATH];
    crashMarkAppend(out, sizeof(out), "", "first.log");
    if (strcmp(out, "first.log") != 0) { printf("append empty: %s\n", out); fails++; }
    crashMarkAppend(out, sizeof(out), "first.log", "first.log");
    if (strcmp(out, "first.log") != 0) { printf("append dup: %s\n", out); fails++; }
    crashMarkAppend(out, sizeof(out), "first.log", "second.log");
    if (strcmp(out, "first.log\nsecond.log") != 0) { printf("append two: %s\n", out); fails++; }

    if (fails) { printf("FAILED: %d\n", fails); return 1; }
    printf("PASS: crash signature / own-PID name / reported-mark list bounds\n");
    return 0;
}
"""


def _c_text(path: pathlib.Path) -> str:
    data = path.read_text().replace('\\', '\\\\').replace('"', '\\"').replace("\n", "\\n")
    return '"' + data + '"'


def _static_json_assembly_checks() -> None:
    """宿主静态断言：心跳 crash 字段必须插进根对象闭合 } 之前，组装结果须为合法 JSON。

    回归 D41 build#2 缺陷：旧装配把 ,\"crash\":{…} 拼到 base JSON 的闭合 } 之后，
    根对象外多出字段，平台按非法 JSON 拒绝（400 TSB_INVALID_REQUEST）。
    """
    src = SRC.read_text()

    # 1) 源码必须是「去末位 } 的插入式」装配：%.*s + blen - 1；禁止把 crash 拼在 base 的 } 之后。
    assert "%.*s" in src, "心跳 body 必须用 %.*s 截断 base 末位 }"
    assert "blen - 1" in src, "心跳装配须用 blen - 1 去掉 base 末位 }"
    assert not re.search(r'snprintf\(body, 40 \* 1024,\s*"%s,\\"crash\\"', src), (
        "旧缺陷形态：crash 被拼到 base 闭合 } 之后（根外多余字段，平台 400 非法 JSON）")

    def _esc(t: str) -> str:
        out = []
        for ch in t:
            if ch == '"' or ch == "\\":
                out.extend(["\\", ch])
            elif ch == "\n":
                out.extend(["\\", "n"])
            elif ch == "\r":
                out.extend(["\\", "r"])
            elif ch == "\t":
                out.extend(["\\", "t"])
            elif ord(ch) < 0x20:
                out.append("\\u%04x" % ord(ch))
            else:
                out.append(ch)
        return "".join(out)

    def _assemble(base: str, crash_text: str) -> str:
        blen = len(base)
        return "%.*s,\"crash\":{\"source\":\"sysmodule_dump\",\"text\":\"%s\"}}" % (
            blen - 1, base, _esc(crash_text))

    # 代表性 base（idle / installing / in_game，字段口径与 main.c 一致）。
    bases = [
        '{"machine_state":"idle","storage_free":123456,"uptime_s":955,'
        '"firmware":"v45","capabilities":["install","remote"]}',
        '{"machine_state":"installing","storage_free":123456,"uptime_s":955,'
        '"firmware":"v45","capabilities":["install","remote"]}',
        '{"machine_state":"in_game","foreground_title_id":"010000000000bda2",'
        '"storage_free":123456,"uptime_s":955,"firmware":"v45",'
        '"capabilities":["install","remote"]}',
    ]
    sample_crash = FIX1.read_text()
    for base in bases:
        assert base.endswith("}"), "base 必须是闭合的 JSON 对象（末位 }）"
        body = _assemble(base, sample_crash)
        obj = json.loads(body)  # 非法 JSON 在此抛 JSONDecodeError
        assert "crash" in obj, "crash 字段须落在根对象内"
        assert obj["crash"]["source"] == "sysmodule_dump"
        # 转义往返：文本里的引号/反斜杠/换行能被正确还原。
        assert obj["crash"]["text"] == sample_crash

    # 反例对照：旧缺陷形态（整串 base + ,\"crash\"）必须无法被 json.loads 接受。
    buggy = bases[0] + ',"crash":{"source":"sysmodule_dump","text":"x"}}'
    try:
        json.loads(buggy)
        raise AssertionError("反例：根外多余字段的旧形态不应被 json.loads 接受")
    except json.JSONDecodeError:
        pass


def main() -> int:
    _static_json_assembly_checks()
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
