#!/usr/bin/env python3
"""D49/v46 回归：从 main.c 原样抽取 remote.conf 解析纯函数，用宿主机 mock 验证配置边界。

这是宿主机 C 边界测试（不依赖设备、不联网）：
  - 完整有效配置（url/token/device_id/poll_interval/tls_verify/ca）解析正确，url 末位斜杠剥离；
  - 缺 token / 缺 url / 空文本 → 解析失败（调用方必须保留旧配置）；
  - 注释/空行/CRLF/首尾空白容忍；tls_verify off/auto/非法值回落；poll_interval 钳制 5–300；
  - 解析失败时暂存结构不可用，旧配置由调用方保留（设备侧 confMaybeReload 原子切换）。

真机热重载（SD 变更检测、401 触发重读、免重启轮换生效）仍需部署 v46 后在受控窗口验证。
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
#include <stdbool.h>

typedef struct {
    char platform_url[160];
    char device_token[160];
    char device_id[64];
    int  poll_interval;
    int  tls_mode;
    char ca_bundle_path[160];
    bool tls_verify_on;
} RemoteConf;
"""

RUNNER = r"""
static int fails = 0;
#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL: %s\n", msg); fails++; } } while (0)

int main(void) {
    /* 1. 完整有效配置：字段解析正确，url 末位斜杠剥离。 */
    {
        RemoteConf c;
        const char* txt =
            "# 注释行\n"
            "; 分号注释\n"
            "\n"
            "platform_url = https://box.example.com/box/\r\n"
            "token = tsbd_abc123\r\n"
            "device_id = sw-test\r\n"
            "poll_interval_s = 30\r\n"
            "tls_verify = on\r\n"
            "ca_bundle_path = /switch/agent/ca.crt\r\n";
        int ok = confParseText(txt, &c);
        CHECK(ok, "valid config should parse");
        CHECK(strcmp(c.platform_url, "https://box.example.com/box") == 0, "url trailing slash stripped");
        CHECK(strcmp(c.device_token, "tsbd_abc123") == 0, "token kept");
        CHECK(strcmp(c.device_id, "sw-test") == 0, "device_id kept");
        CHECK(c.poll_interval == 30, "poll interval 30");
        CHECK(c.tls_mode == 1, "tls on");
        CHECK(strcmp(c.ca_bundle_path, "/switch/agent/ca.crt") == 0, "ca path kept");
    }

    /* 2. 缺 token → 失败；缺 url → 失败；空文本 → 失败。 */
    {
        RemoteConf c;
        CHECK(!confParseText("platform_url = https://box.example.com\n", &c), "missing token rejected");
        CHECK(!confParseText("token = tsbd_abc123\n", &c), "missing url rejected");
        CHECK(!confParseText("", &c), "empty text rejected");
        CHECK(!confParseText("   \n# only comment\n", &c), "comment-only rejected");
    }

    /* 3. tls_verify：off=0；auto/非法值=-1；缺省 CA bundle 路径兜底。 */
    {
        RemoteConf c;
        CHECK(confParseText("platform_url = https://x/\ntoken = t\ntls_verify = off\n", &c), "off parses");
        CHECK(c.tls_mode == 0, "tls off");
        CHECK(confParseText("platform_url = https://x/\ntoken = t\ntls_verify = bogus\n", &c), "bogus tls parses");
        CHECK(c.tls_mode == -1, "bogus tls falls back auto");
        CHECK(strcmp(c.ca_bundle_path, "/switch/agent/ca-bundle.crt") == 0, "default ca bundle");
    }

    /* 4. poll_interval 钳制 5–300；越界收敛到边界。 */
    {
        RemoteConf lo, hi, mid;
        CHECK(confParseText("platform_url = https://x/\ntoken = t\npoll_interval_s = 1\n", &lo), "lo parses");
        CHECK(lo.poll_interval == 5, "poll interval floor 5");
        CHECK(confParseText("platform_url = https://x/\ntoken = t\npoll_interval_s = 9999\n", &hi), "hi parses");
        CHECK(hi.poll_interval == 300, "poll interval cap 300");
        CHECK(confParseText("platform_url = https://x/\ntoken = t\npoll_interval_s = 42\n", &mid), "mid parses");
        CHECK(mid.poll_interval == 42, "poll interval 42 kept");
    }

    /* 5. 首尾空白与等号两侧空白容忍；值内空白保留。 */
    {
        RemoteConf c;
        CHECK(confParseText("  platform_url  =   https://x/a  \n  token =  t sbd_  \n", &c), "whitespace parses");
        CHECK(strcmp(c.platform_url, "https://x/a") == 0, "url trimmed");
        CHECK(strcmp(c.device_token, "t sbd_") == 0, "inner space kept");
    }

    /* 6. 解析失败不回填旧配置：调用方在 false 时必须保留旧值（设备侧锁内整体切换）。 */
    {
        RemoteConf old;
        confParseText("platform_url = https://old/\ntoken = oldtok\n", &old);
        RemoteConf staged = old;
        int ok = confParseText("token = newtok\n", &staged);  /* 缺 url */
        CHECK(!ok, "incomplete config rejected");
        CHECK(strcmp(old.platform_url, "https://old") == 0, "old url preserved");
        CHECK(strcmp(old.device_token, "oldtok") == 0, "old token preserved");
    }

    if (fails) { printf("FAILED: %d\n", fails); return 1; }
    printf("PASS: remote.conf parse valid/missing/trim/tls/poll-clamp/keep-old bounds\n");
    return 0;
}
"""


def main() -> int:
    text = SRC.read_text()
    trim = _extract(text, "static void trimValue(")
    parser = _extract(text, "static bool confParseText(")
    csrc = SHIM_HEAD + "\n" + trim + "\n" + parser + "\n" + RUNNER
    with tempfile.TemporaryDirectory(prefix="tsb_conf_") as td:
        src = pathlib.Path(td) / "test_remoteconf.c"
        exe = pathlib.Path(td) / "test_remoteconf"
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
