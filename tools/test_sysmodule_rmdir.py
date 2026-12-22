#!/usr/bin/env python3
"""v44 回归：从 main.c 原样抽取 RMDIR 校验/处理函数，用 mock FS 验证路径越界与空目录边界。

这是宿主机 C 边界测试（不依赖设备）；真机 RMDIR 仍需主代理授权部署 v44 后验证。
覆盖：
  - `/switch/agent/` 下空目录 → 删除成功，delete 被调用；
  - 非空目录 → `nonempty`，delete 不被调用；
  - 文件路径 → `notdir`，delete 不被调用；
  - `/`、`/switch`、agent 根、系统目录、`..`/`.` 穿越 → 明确错误码，delete 不被调用；
  - 超长路径 → `path_long`；缺参数 → `args`。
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

typedef int Result;
typedef long long s64;
typedef int8_t s8;
#define FS_MAX_PATH 0x301
#define R_FAILED(x) ((x) < 0)
#define R_SUCCEEDED(x) ((x) >= 0)
#define FsDirEntryType_Dir 0
#define FsDirEntryType_File 1
typedef struct { char name[FS_MAX_PATH]; s8 type; } FsDirectoryEntry;
typedef struct { char path[FS_MAX_PATH]; int idx; } FsDir;
typedef struct { int dummy; } FsFileSystem;
#define FsDirOpenMode_ReadFiles 2
#define FsDirOpenMode_ReadDirs 1
#define AGENT_DIR_PREFIX "/switch/agent/"
#define AGENT_DIR_ROOT "/switch/agent"
typedef int FsDirEntryType;

typedef struct { const char* parent; const char* name; int type; } MockEnt;
static const char* g_dirs[] = {
    "/switch/agent/tsb_v43_probe",  /* 空目录（无任何子项） */
    "/switch/agent/sub",            /* 非空目录 */
};
static const MockEnt g_ents[] = {
    {"/switch/agent/sub",      "child", 1},  /* 子目录 */
    {"/switch/agent/push.nsp", "",      2},  /* 文件 */
};
static const int g_nents = sizeof(g_ents) / sizeof(g_ents[0]);

static int g_deleted = 0;
static char g_deleted_path[FS_MAX_PATH] = "";
static char g_resp[2048];
static int g_resp_len = 0;

static int fsOpenSdCardFileSystem(FsFileSystem* sd) { (void)sd; return 0; }
static void fsFsClose(FsFileSystem* sd) { (void)sd; }

static int entry_type(const char* path) {
    for (size_t i = 0; i < sizeof(g_dirs) / sizeof(g_dirs[0]); i++) {
        if (strcmp(g_dirs[i], path) == 0) return 1;
    }
    for (int i = 0; i < g_nents; i++) {
        if (strcmp(g_ents[i].parent, path) == 0) return g_ents[i].type;
    }
    return -1;
}

static int fsFsGetEntryType(FsFileSystem* sd, const char* path, FsDirEntryType* out) {
    (void)sd;
    int t = entry_type(path);
    if (t < 0) return -1;
    *out = (t == 1) ? FsDirEntryType_Dir : FsDirEntryType_File;
    return 0;
}

static int fsFsOpenDirectory(FsFileSystem* sd, const char* path, int mode, FsDir* d) {
    (void)sd; (void)mode;
    if (entry_type(path) < 0) return -1;
    memcpy(d->path, path, strlen(path) + 1);
    d->idx = 0;
    return 0;
}

static int fsDirRead(FsDir* d, s64* nr, int count, FsDirectoryEntry* ent) {
    (void)count;
    while (d->idx < g_nents) {
        const MockEnt* e = &g_ents[d->idx++];
        if (strcmp(e->parent, d->path) == 0) {
            size_t n = strlen(e->name);
            if (n >= FS_MAX_PATH) return -1;
            memcpy(ent->name, e->name, n + 1);
            ent->type = (s8)((e->type == 1) ? FsDirEntryType_Dir : FsDirEntryType_File);
            *nr = 1;
            return 0;
        }
    }
    *nr = 0;
    return 0;
}
static void fsDirClose(FsDir* d) { (void)d; }

static Result fsFsDeleteDirectory(FsFileSystem* sd, const char* path) {
    (void)sd;
    g_deleted = 1;
    memcpy(g_deleted_path, path, strlen(path) + 1);
    return 0;
}

static void dispSend(int c, const char* p, long n) {
    (void)c;
    if (n <= 0) return;
    if (g_resp_len + n >= (int)sizeof(g_resp)) n = (int)sizeof(g_resp) - 1 - g_resp_len;
    memcpy(g_resp + g_resp_len, p, (size_t)n);
    g_resp_len += (int)n;
    g_resp[g_resp_len] = 0;
}
"""

RUNNER = r"""
static int run_case(const char* cmd) {
    g_deleted = 0; g_deleted_path[0] = 0; g_resp[0] = 0; g_resp_len = 0;
    cmdRmdir(1, cmd);
    return g_deleted;
}

int main(void) {
    int fails = 0;
    const char* reason = "";
    /* 1. 空目录：允许删除 */
    if (run_case("RMDIR /switch/agent/tsb_v43_probe") != 1) { printf("case1: delete not called\n"); fails++; }
    if (strstr(g_resp, "rc=0x00000000") == NULL) { printf("case1: bad resp %s\n", g_resp); fails++; }

    /* 2. 非空目录：拒绝，不删 */
    if (run_case("RMDIR /switch/agent/sub") != 0) { printf("case2: delete called on nonempty\n"); fails++; }
    if (strstr(g_resp, "nonempty") == NULL) { printf("case2: bad resp %s\n", g_resp); fails++; }

    /* 3. 文件：拒绝，不删 */
    if (run_case("RMDIR /switch/agent/push.nsp") != 0) { printf("case3: delete called on file\n"); fails++; }
    if (strstr(g_resp, "notdir") == NULL) { printf("case3: bad resp %s\n", g_resp); fails++; }

    /* 4. 根目录 / */
    if (run_case("RMDIR /") != 0) { printf("case4: delete on /\n"); fails++; }
    if (strstr(g_resp, "path_scope") == NULL) { printf("case4: bad resp %s\n", g_resp); fails++; }

    /* 5. /switch 不在 agent 下 */
    if (run_case("RMDIR /switch") != 0) { printf("case5: delete on /switch\n"); fails++; }
    if (strstr(g_resp, "path_scope") == NULL) { printf("case5: bad resp %s\n", g_resp); fails++; }

    /* 6. agent 根目录本身禁止删除 */
    if (run_case("RMDIR /switch/agent") != 0) { printf("case6: delete on agent root\n"); fails++; }
    if (strstr(g_resp, "path_scope") == NULL) { printf("case6: bad resp %s\n", g_resp); fails++; }

    /* 7. .. 穿越 */
    if (run_case("RMDIR /switch/agent/../other") != 0) { printf("case7: delete on ..\n"); fails++; }
    if (strstr(g_resp, "path_escape") == NULL) { printf("case7: bad resp %s\n", g_resp); fails++; }

    /* 8. . 段 */
    if (run_case("RMDIR /switch/agent/./x") != 0) { printf("case8: delete on .\n"); fails++; }
    if (strstr(g_resp, "path_escape") == NULL) { printf("case8: bad resp %s\n", g_resp); fails++; }

    /* 9. 系统目录范围外 */
    if (run_case("RMDIR /atmosphere/contents/010000000000bda2/exefs.nsp") != 0) {
        printf("case9: delete outside scope\n"); fails++;
    }
    if (strstr(g_resp, "path_scope") == NULL) { printf("case9: bad resp %s\n", g_resp); fails++; }

    /* 10. 超长路径（解析层 %511s 截断；校验器对 FS_MAX_PATH 长度直接拒绝） */
    char longp[FS_MAX_PATH + 4];
    snprintf(longp, sizeof(longp), "/switch/agent/%s", "L");
    size_t base = strlen(longp);
    for (size_t i = base; i < FS_MAX_PATH; i++) longp[i] = 'L';
    longp[FS_MAX_PATH] = 0;
    if (agentDirAllowed(longp, &reason) == 0) { printf("case10: long allowed\n"); fails++; }
    if (strcmp(reason, "path_long") != 0) { printf("case10: reason=%s\n", reason); fails++; }
    char cmd[FS_MAX_PATH + 16];
    snprintf(cmd, sizeof(cmd), "RMDIR %s", longp);
    if (run_case(cmd) != 0) { printf("case10: delete on long path\n"); fails++; }
    if (strstr(g_resp, "rc=0x") == NULL) { printf("case10: bad resp %s\n", g_resp); fails++; }

    /* 11. 缺参数 */
    if (run_case("RMDIR ") != 0) { printf("case11: delete on missing arg\n"); fails++; }
    if (strstr(g_resp, "args") == NULL) { printf("case11: bad resp %s\n", g_resp); fails++; }

    /* 校验器：空路径 */
    if (agentDirAllowed("", &reason) == 0) { printf("case12: empty allowed\n"); fails++; }
    if (strcmp(reason, "path_empty") != 0) { printf("case12: reason=%s\n", reason); fails++; }
    (void)reason;

    if (fails) { printf("FAILED: %d\n", fails); return 1; }
    printf("PASS: RMDIR scope/escape/empty-dir/nonempty/notdir/long/bounds\n");
    return 0;
}
"""


def main() -> int:
    text = SRC.read_text()
    validator = _extract(text, "static int agentDirAllowed(")
    handler = _extract(text, "static void cmdRmdir(")
    csrc = SHIM_HEAD + "\n" + validator + "\n" + handler + "\n" + RUNNER
    with tempfile.TemporaryDirectory(prefix="tsb_rmdir_") as td:
        src = pathlib.Path(td) / "test_rmdir.c"
        exe = pathlib.Path(td) / "test_rmdir"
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
