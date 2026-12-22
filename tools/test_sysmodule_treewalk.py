#!/usr/bin/env python3
"""D32/v43 回归：从 main.c 原样抽取 treeWalk，用 mock FS 验证 depth=4、多子目录与长路径边界。

这是宿主机 C 边界测试（不依赖设备）；真机 TREE /switch 4 仍需用户授权部署 v43 后验证。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "device-agent/sysmodule/source/main.c"
EXPECT_LINES = 1 + 32 + 32 * 4 + 32 * 4 * 2 + 32 * 4 * 2 * 2  # 929


def extract_treewalk(text: str) -> str:
    start = text.index("#define TREE_MAX_DEPTH")
    fn = text.index("static int treeWalk(", start)
    brace = text.index("{", fn)
    depth = 0
    end = None
    for i in range(brace, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end is None:
        raise SystemExit("treeWalk 函数体未闭合")
    body = text[start:end]
    assert "char subs[" not in body, "treeWalk 仍在递归栈帧分配 subs 数组"
    assert "malloc(" in body and "free(subs)" in body
    assert "TREE_MAX_DEPTH" in body and "TREE_MAX_CHILDREN 32" in body
    assert "plen + 1 + elen < FS_MAX_PATH" in body
    assert "n >= (int)sizeof(line)" in body
    return body


def build_mock_tree() -> tuple[str, str]:
    entries: list[tuple[str, str, int]] = []
    # root: 1 overly long dir (must be skipped by FS_MAX_PATH check) + 40 dirs + 3 files
    longname = "L" * 765
    entries.append(("/switch", longname, 1))
    for d in range(40):
        entries.append(("/switch", f"d{d:02d}", 1))
    for i in range(3):
        entries.append(("/switch", f"rootfile{i}", 0))
    for d in range(40):
        dp = f"/switch/d{d:02d}"
        for c in range(4):
            entries.append((dp, f"c{c:02d}", 1))
        entries.append((dp, "dfile", 0))
        for c in range(4):
            cp = f"{dp}/c{c:02d}"
            for g in range(2):
                entries.append((cp, f"g{g}", 1))
            entries.append((cp, "cfile", 0))
            for g in range(2):
                gp = f"{cp}/g{g}"
                for h in range(2):
                    entries.append((gp, f"h{h}", 1))
                entries.append((gp, "gfile", 0))
                for h in range(2):
                    hp = f"{gp}/h{h}"
                    entries.append((hp, "k0", 1))  # depth 5: must not be visited
                    entries.append((hp, "hfile", 0))
    lines = []
    lines.append("typedef struct { const char* parent; const char* name; int type; } MockEnt;")
    lines.append("static const MockEnt g_ents[] = {")
    for parent, name, typ in entries:
        lines.append(f'  {{"{parent}", "{name}", {typ}}},')
    lines.append("};")
    lines.append(f"static const int g_nents = {len(entries)};")
    return "\n".join(lines), longname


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
#define FsDirEntryType_Dir 1
typedef struct { char name[FS_MAX_PATH]; s8 type; } FsDirectoryEntry;
typedef struct { char path[FS_MAX_PATH]; int idx; } FsDir;
typedef struct { int dummy; } FsFileSystem;
#define FsDirOpenMode_ReadFiles 1
#define FsDirOpenMode_ReadDirs 2
static int fsFsOpenDirectory(FsFileSystem* sd, const char* path, int mode, FsDir* d);
static int fsDirRead(FsDir* d, s64* nr, int count, FsDirectoryEntry* ent);
static void fsDirClose(FsDir* d);
static void dispSend(int c, const char* p, long n);

"""

SHIM_AFTER = r"""
static int fsFsOpenDirectory(FsFileSystem* sd, const char* path, int mode, FsDir* d) {
    (void)sd; (void)mode;
    size_t n = strlen(path);
    if (n >= FS_MAX_PATH) return -1;
    memcpy(d->path, path, n + 1);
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
            ent->type = (s8)e->type;
            *nr = 1;
            return 0;
        }
    }
    *nr = 0;
    return 0;
}
static void fsDirClose(FsDir* d) { (void)d; }
static int g_out_lines = 0;
static int g_out_overflow = 0;
static char g_has_too_deep = 0;
static void dispSend(int c, const char* p, long n) {
    (void)c;
    if (n <= 0 || n >= 600) { g_out_overflow = 1; return; }
    if (memchr(p, '\0', (size_t)n) != NULL) { g_out_overflow = 1; }
    g_out_lines++;
    if (strstr(p, "/k0 ") != NULL) g_has_too_deep = 1;
}
int main(void) {
    FsFileSystem sd = {0};
    int lines = 0;
    int rc = treeWalk(1, &sd, "/switch", 0, 4, &lines);
    printf("rc=%d lines=%d out=%d overflow=%d too_deep=%d\n",
           rc, lines, g_out_lines, g_out_overflow, (int)g_has_too_deep);
    if (rc != 0 || lines != EXPECT_LINES || g_out_lines != EXPECT_LINES) return 1;
    if (g_out_overflow || g_has_too_deep) return 2;
    /* 超过 4 的请求也必须被 clamp 到 4（同 cmdTree 的约束） */
    int lines2 = 0;
    FsFileSystem sd2 = {0};
    int rc2 = treeWalk(2, &sd2, "/switch", 0, 99, &lines2);
    printf("clamp rc=%d lines=%d (expect %d)\n", rc2, lines2, EXPECT_LINES);
    if (rc2 != 0 || lines2 != EXPECT_LINES) return 3;
    return 0;
}
"""


def main() -> int:
    text = SRC.read_text()
    fn = extract_treewalk(text)
    tree_c, _ = build_mock_tree()
    csrc = SHIM_HEAD + tree_c + "\n" + fn + "\n" + SHIM_AFTER.replace("EXPECT_LINES", str(EXPECT_LINES))
    with tempfile.TemporaryDirectory(prefix="tsb_treewalk_") as td:
        src = pathlib.Path(td) / "test_treewalk.c"
        exe = pathlib.Path(td) / "test_treewalk"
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
    print("PASS: treeWalk depth<=4 / 32 children / FS_MAX_PATH bound / line clamp")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
