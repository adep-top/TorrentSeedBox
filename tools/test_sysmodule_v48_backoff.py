#!/usr/bin/env python3
"""v48 回归：从 main.c 原样抽取任务通道退避纯函数，宿主 C 验证间隔语义（docs/17 §H H1）。

这是宿主机 C 边界测试（不依赖设备、不联网）：
  - 忙时（上一轮执行过任务）下一轮间隔 0：回包后立即连拉，不叠加上一轮睡眠；
  - 有待重试回写时回到基值 TASK_POLL_BASE；
  - 空闲时翻倍退避，封顶 TASK_POLL_CAP；prev 已到上限后保持上限；
  - 常量口径：base=2s、cap=10s、长轮询 wait=18s。

真机端到端时延仍需部署 v48 后在受控窗口验证；本文件只做源码级边界断言。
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
typedef unsigned int u32;

#define TASK_POLL_BASE 2u
#define TASK_POLL_CAP 10u
#define TASK_LONGPOLL_WAIT 18u
"""

RUNNER = r"""
static int fails = 0;
#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL: %s\n", msg); fails++; } } while (0)

int main(void) {
    /* 1. 忙时：立即连拉，下一轮间隔为 0（不睡眠）。 */
    CHECK(taskNextInterval(1, 0, 2) == 0, "case1: busy 应返回 0");
    CHECK(taskNextInterval(1, 1, 10) == 0, "case1: busy 优先于 activity");

    /* 2. 有待重试回写：回到基值 2s。 */
    CHECK(taskNextInterval(0, 1, 8) == TASK_POLL_BASE, "case2: activity 应回基值");

    /* 3. 空闲翻倍：2 -> 4 -> 8 -> 10（封顶），已在上限保持 10。 */
    CHECK(taskNextInterval(0, 0, 2) == 4, "case3: 2 翻倍应为 4");
    CHECK(taskNextInterval(0, 0, 4) == 8, "case3: 4 翻倍应为 8");
    CHECK(taskNextInterval(0, 0, 8) == TASK_POLL_CAP, "case3: 8 应封顶到 10");
    CHECK(taskNextInterval(0, 0, TASK_POLL_CAP) == TASK_POLL_CAP, "case3: 已在上限应保持");

    /* 4. 常量表观：base=2、cap=10、wait=18。 */
    CHECK(TASK_POLL_BASE == 2u, "case4: base 应为 2");
    CHECK(TASK_POLL_CAP == 10u, "case4: cap 应为 10");
    CHECK(TASK_LONGPOLL_WAIT == 18u, "case4: wait 应为 18");

    if (fails) { printf("FAILED: %d\n", fails); return 1; }
    printf("PASS: v48 task channel backoff: busy=0 / activity=base / idle capped\n");
    return 0;
}
"""


def main() -> int:
    text = SRC.read_text()
    # 常量口径与源码一致：抽源码里的宏值做交叉断言，防止测试与实现漂移。
    m_base = re.search(r"#define TASK_POLL_BASE\s+(\d+)u", text)
    m_cap = re.search(r"#define TASK_POLL_CAP\s+(\d+)u", text)
    m_wait = re.search(r"#define TASK_LONGPOLL_WAIT\s+(\d+)u", text)
    assert m_base and m_cap and m_wait, "v48 常量宏未找到"
    assert int(m_base.group(1)) == 2 and int(m_cap.group(1)) == 10 and int(m_wait.group(1)) == 18

    fn = _extract(text, "static u32 taskNextInterval(")
    csrc = SHIM_HEAD + "\n" + fn + "\n" + RUNNER
    with tempfile.TemporaryDirectory(prefix="tsb_v48_backoff_") as td:
        src = pathlib.Path(td) / "test_v48_backoff.c"
        exe = pathlib.Path(td) / "test_v48_backoff"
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
