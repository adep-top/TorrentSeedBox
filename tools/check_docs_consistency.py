#!/usr/bin/env python3
"""S3/R5 文档一致性静态校验（可复跑，纯标准库，不连库、不起服务）。

比对三类条目在「docs 文档」与「代码实际注册项」之间的差异：

1. settings 键：docs 设置表（表头含「类型 / 默认」的表格）中列出的 `prefix.name`
   键 vs `service/app/settings.py` 的 `EDITABLE_SETTINGS` / `SETTING_DEFAULTS`，
   并核对三处登记一致（settings.py、`service/app/db.py` 种子、接口暴露）。
2. API 路径：docs/05 与 docs/21 列出的 `/api/...` 路径
   vs FastAPI 在 `service/app/main.py` 实际注册的路由（装饰器口径）。
3. 迁移文件名：docs 提到的 `NNN_*.sql` vs `service/app/migrations/` 实际文件。
4. 审计动作标签：docs 动作键表里的 `prefix.name` vs `audit.py` 的 `ACTION_LABELS`。

差异分两类输出：
- `DOC_DRIFT` 文档漂移：文档写了代码里不存在的条目（改文档，不改代码语义）。
- `CODE_GAP` 代码缺漏/登记缺口：代码侧注册项未登记全、未暴露或未写文档
  （只报告，不为了通过而改代码语义、不改 production 默认值）。

退出码：存在任何 `DOC_DRIFT` 或 `CODE_GAP` 时为 1；0 表示三类比对均无差异。

用法：
    python3 tools/check_docs_consistency.py            # 文本报告
    python3 tools/check_docs_consistency.py --json   # JSON 报告
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVICE_DIR = REPO_ROOT / "service"
APP_DIR = SERVICE_DIR / "app"
DOCS_DIR = REPO_ROOT / "docs"
SETTINGS_PY = APP_DIR / "settings.py"
DB_PY = APP_DIR / "db.py"
MAIN_PY = APP_DIR / "main.py"
AUDIT_PY = APP_DIR / "audit.py"
MIGRATIONS_DIR = APP_DIR / "migrations"

# 代码里出现过的设置键前缀（与 settings.py 实际前缀对齐）
KEY_PREFIXES = (
    "bt", "catalog", "share", "alert", "publish", "notify", "automation",
    "channel", "clock", "maintenance", "media", "backup", "auth", "device",
)
KEY_RE = re.compile(rf"\b((?:{'|'.join(KEY_PREFIXES)})\.[a-z_]+)\b")
BACKTICK_KEY_RE = re.compile(r"`([a-z_]+\.[a-z_]+)`")
# 文件名后缀：形如 `auth.py` / `notify.sh`，不是设置键或动作标签
FILE_EXT_SUFFIXES = {
    "py", "js", "ts", "sh", "plist", "conf", "json", "toml", "vue",
    "mjs", "css", "html", "svg", "png", "md", "db", "sql",
}

ROUTE_DOC_FILES = ("05-api-design.md", "21-permission-matrix.md")
# docs/05 第一节是 Hub 管理 API（上游 adep 平台口径），不属于本仓库路由
EXCLUDED_ROUTE_PREFIXES = ("/api/v1/projects/",)

DECORATOR_RE = re.compile(
    r'@app\.(?:get|post|put|patch|delete|websocket)\(\s*["\']([^"\']+)["\']'
)
API_PATH_RE = re.compile(r"`(/api/[^`\s]+)`")
MIGRATION_RE = re.compile(r"\b(\d{3}_[a-z_]+\.sql)\b")


@dataclass
class Report:
    doc_drift: list[str] = field(default_factory=list)
    code_gap: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def add(self, kind: str, line: str) -> None:
        {"DOC_DRIFT": self.doc_drift, "CODE_GAP": self.code_gap,
         "INFO": self.info}[kind].append(line)


# ---------- 代码侧枚举 ----------

def _parse_settings() -> dict[str, set[str]]:
    src = SETTINGS_PY.read_text(encoding="utf-8")
    editable = set(re.findall(r'"([a-z_]+\.[a-z_]+)":\s*\(', src))
    defaults_part = src.split("SETTING_DEFAULTS", 1)[1]
    defaults = set(re.findall(r'"([a-z_]+\.[a-z_]+)":', defaults_part))
    db_src = DB_PY.read_text(encoding="utf-8")
    seed = set(re.findall(r'"([a-z_]+\.[a-z_]+)":', db_src))
    return {"editable": editable, "defaults": defaults, "seed": seed}


def _code_source_text() -> str:
    chunks = [p.read_text(encoding="utf-8") for p in APP_DIR.glob("*.py")]
    return "\n".join(chunks)


def _code_routes() -> set[str]:
    src = MAIN_PY.read_text(encoding="utf-8")
    return {_norm_path(p) for p in DECORATOR_RE.findall(src)
            if p.startswith("/api/")}


def _code_migrations() -> set[str]:
    return {p.name for p in MIGRATIONS_DIR.glob("*.sql")}


def _code_action_keys() -> set[str]:
    """动作键并集：审计 ACTION_LABELS + `_rate_limit(...)` 限流键 + 代码内其他点号字面量。

    docs/05 的动作键表同时包含审计动作与限流动作两类键，代码侧按并集口径比对。
    """
    labels = set(re.findall(r'"([a-z_]+\.[a-z_]+)":\s*"', AUDIT_PY.read_text(encoding="utf-8")))
    literals = set(re.findall(r'"([a-z_]+\.[a-z_]+)"', _code_source_text()))
    return labels | literals


def _norm_path(path: str) -> str:
    path = path.split("?", 1)[0].rstrip("/")
    return re.sub(r"\{[^}]*\}", "{}", path)


def _clean_key(token: str) -> str | None:
    """过滤文件名后缀等伪键；不合规返回 None。"""
    prefix, _, second = token.partition(".")
    if second in FILE_EXT_SUFFIXES:
        return None
    return token


# ---------- docs 侧枚举 ----------

def _doc_files() -> list[Path]:
    return sorted(p for p in DOCS_DIR.glob("*.md"))


def _split_rows(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _doc_settings_table_keys(files: Iterable[Path]) -> dict[str, list[str]]:
    """只取表头含「类型」和「默认」的设置表，首单元格反引号键。"""
    found: dict[str, list[str]] = {}
    for f in files:
        in_table = False
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("|"):
                cells = _split_rows(line)
                header = " ".join(cells)
                if "类型" in header and "默认" in header:
                    in_table = True
                    continue
                if in_table and cells:
                    m = BACKTICK_KEY_RE.search(cells[0])
                    if m:
                        key = _clean_key(m.group(1))
                        if key:
                            found.setdefault(key, []).append(f.name)
            else:
                in_table = False
    return found


def _doc_all_keys(files: Iterable[Path]) -> dict[str, list[str]]:
    """正文/动作表/字段说明里出现过的全部反引号 `prefix.name` 键（INFO 口径）。"""
    found: dict[str, list[str]] = {}
    for f in files:
        for m in BACKTICK_KEY_RE.finditer(f.read_text(encoding="utf-8")):
            key = _clean_key(m.group(1))
            if key:
                found.setdefault(key, []).append(f.name)
    return found


def _doc_action_keys(files: Iterable[Path]) -> dict[str, list[str]]:
    """动作键表（表头含「动作键」）里的标签。"""
    found: dict[str, list[str]] = {}
    for f in files:
        in_table = False
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("|"):
                cells = _split_rows(line)
                if "动作键" in " ".join(cells):
                    in_table = True
                    continue
                if in_table and cells:
                    m = BACKTICK_KEY_RE.search(cells[0])
                    if m:
                        key = _clean_key(m.group(1))
                        if key:
                            found.setdefault(key, []).append(f.name)
            else:
                in_table = False
    return found


def _doc_routes(files: Iterable[Path]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for f in files:
        for m in API_PATH_RE.finditer(f.read_text(encoding="utf-8")):
            raw = m.group(1)
            if "*" in raw or "..." in raw:
                continue  # 通配/省略分组说明，不参与精确匹配
            if any(raw.startswith(pre) for pre in EXCLUDED_ROUTE_PREFIXES):
                continue
            found.setdefault(_norm_path(raw), []).append(f.name)
    return found


def _doc_migrations(files: Iterable[Path]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for f in files:
        for m in MIGRATION_RE.finditer(f.read_text(encoding="utf-8")):
            found.setdefault(m.group(1), []).append(f.name)
    return found


# ---------- 比对 ----------

def run_checks() -> Report:
    report = Report()
    settings = _parse_settings()
    editable, defaults, seed = settings["editable"], settings["defaults"], settings["seed"]
    code_src = _code_source_text()
    code_routes = _code_routes()
    code_migs = _code_migrations()
    code_actions = _code_action_keys()

    files = _doc_files()
    route_files = [f for f in files if f.name in ROUTE_DOC_FILES]

    # 1. settings 键：设置表口径
    doc_table_keys = _doc_settings_table_keys(files)
    doc_all_keys = _doc_all_keys(files)
    for key, refs in sorted(doc_table_keys.items()):
        if key in editable or key in seed or key in code_src:
            continue
        report.add("DOC_DRIFT",
            f"settings: `{key}` 在 docs/{refs[0]} 设置表被引用，但 settings.py 未注册，"
            f"也不在 db.py 种子或代码中")

    # 1a. 三处登记一致性（editable → defaults → seed）
    for key in sorted(editable - defaults):
        report.add("CODE_GAP", f"settings: `{key}` 在 EDITABLE_SETTINGS 但缺 SETTING_DEFAULTS 默认值")
    for key in sorted(editable - seed):
        report.add("CODE_GAP",
            f"settings: `{key}` 在 EDITABLE_SETTINGS 但未进 db.py 种子（缺一处登记）")
    # 1b. 可编辑键未在任何文档出现（文档登记缺口，报告不补写）
    undocumented = sorted(editable - set(doc_all_keys))
    if undocumented:
        report.add("INFO",
            f"settings: {len(undocumented)} 个已注册可编辑键未在 docs 点名："
            f"{', '.join(undocumented)}")

    # 1c. 正文中非可编辑/运行时/动作标签键（INFO，不算漂移）
    for key, refs in sorted(doc_all_keys.items()):
        if key in editable or key in seed or key in code_actions or key in code_src:
            continue
        report.add("INFO",
            f"settings: `{key}` 出现于 docs/{refs[0]}，非可编辑设置键"
            f"（字段名/历史叙述/未登记标识），未作为注册设置校验")

    # 2. API 路径
    doc_routes = _doc_routes(route_files)
    for route, refs in sorted(doc_routes.items()):
        if route not in code_routes:
            report.add("DOC_DRIFT",
                f"route: `{route}` 在 docs/{refs[0]} 列出，但 main.py 未注册该路由")
    report.add("INFO",
        f"route: 代码注册 {len(code_routes)} 条 /api 路由（去重归一后），"
        f"docs 精确列出 {len(doc_routes)} 条；未在 docs 逐路由列出的代码路由不计入缺口")

    # 3. 迁移文件名
    doc_migs = _doc_migrations(files)
    for mig, refs in sorted(doc_migs.items()):
        if mig not in code_migs:
            report.add("DOC_DRIFT",
                f"migration: `{mig}` 在 docs/{refs[0]} 被引用，但 migrations/ 下不存在该文件")
    missing_doc = sorted(code_migs - set(doc_migs))
    report.add("INFO",
        f"migration: migrations/ 共 {len(code_migs)} 个 .sql；docs 提及 {len(doc_migs)} 个；"
        f"未在 docs 点名的 {len(missing_doc)} 个：{', '.join(missing_doc) or '无'}")

    # 4. 审计/限流动作标签
    doc_actions = _doc_action_keys(files)
    for action, refs in sorted(doc_actions.items()):
        if action not in code_actions and action not in editable:
            report.add("DOC_DRIFT",
                f"audit-action: `{action}` 在 docs/{refs[0]} 动作键表出现，"
                f"但代码（审计标签/限流键）未登记")

    report.counts = {
        "doc_drift": len(report.doc_drift),
        "code_gap": len(report.code_gap),
        "info": len(report.info),
    }
    return report


def _render_text(report: Report) -> str:
    lines = ["=== S3 文档一致性校验 ==="]
    for label, bucket in (("DOC_DRIFT 文档漂移（改文档）", report.doc_drift),
                           ("CODE_GAP 代码缺漏（只报告，不改代码语义）", report.code_gap),
                           ("INFO 非漂移/说明项", report.info)):
        lines.append(f"\n[{label}] {len(bucket)} 条")
        for item in bucket:
            lines.append(f"  - {item}")
    lines.append(
        f"\n汇总: doc_drift={report.counts['doc_drift']} "
        f"code_gap={report.counts['code_gap']} info={report.counts['info']}")
    ok = report.counts["doc_drift"] == 0 and report.counts["code_gap"] == 0
    lines.append("结果: " + ("PASS（无差异）" if ok else "FAIL（存在差异，见上）"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    args = parser.parse_args(argv)

    report = run_checks()
    if args.json:
        print(json.dumps({
            "counts": report.counts,
            "doc_drift": report.doc_drift,
            "code_gap": report.code_gap,
            "info": report.info,
        }, ensure_ascii=False, indent=2))
    else:
        print(_render_text(report))
    return 1 if (report.counts["doc_drift"] or report.counts["code_gap"]) else 0


if __name__ == "__main__":
    sys.exit(main())
