"""D32/v43 静态回归：treeWalk 不得在递归栈帧放大数组。

版本串断言已移至 test_sysmodule_v44_static.py（当前基线 v44）；v43 稳定产物哈希见
device-agent/sysmodule/backups/artifact-manifest.json。
"""
from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN = ROOT / "device-agent/sysmodule/source/main.c"


def _treewalk_body() -> str:
    text = MAIN.read_text()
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


def test_treewalk_stack_safe_bounds() -> None:
    body = _treewalk_body()
    assert "char subs[" not in body
    assert "malloc(" in body and "free(subs)" in body
    for needle in (
        "TREE_MAX_DEPTH",
        "TREE_MAX_CHILDREN",
        "plen + 1 + elen < FS_MAX_PATH",
        "n >= (int)sizeof(line)",
        "depth > TREE_MAX_DEPTH",
    ):
        assert needle in MAIN.read_text()
    assert "if (depth > TREE_MAX_DEPTH) depth = TREE_MAX_DEPTH;" in MAIN.read_text()
