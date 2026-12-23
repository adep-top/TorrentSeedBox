#!/usr/bin/env python3
"""自动发版辅助脚本：按 Conventional Commits 推断下一个版本、改写版本号、生成 Release 说明。

零第三方依赖（仅 stdlib + git CLI），由 `.github/workflows/release.yml` 在 push 到 main 时调用，
也可在本地联调 / 复现：

    python3 tools/release_next.py plan --repo .
    python3 tools/release_next.py bump --version 0.3.0 --repo .
    python3 tools/release_next.py notes --from v0.2.1 --to v0.3.0 --repo .

定版规则（0.x 阶段与 1.0+ 区分）：
- 破坏性变更（`type!:` / `type(scope)!:`）：>=1.0 升 major，0.x 升 minor
- `feat`：升 minor
- `fix` / `perf`：升 patch
- 仅 `docs` / `test` / `chore` / `style` / `refactor` / `ci`：不发版（bump=none）
- `chore(release):` 版本提交自身不计入
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# 版本号三处对齐（docs/16 §3.1）
VERSION_TARGETS = (
    ("service/pyproject.toml", re.compile(r'(^version\s*=\s*")([^"]+)(")', re.M)),
    ("service/web/package.json", re.compile(r'("version"\s*:\s*")([^"]+)(")')),
    ("service/app/__init__.py", re.compile(r'(__version__\s*=\s*")([^"]+)(")')),
)

SUBJECT_RE = re.compile(r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<desc>.+)$")
RELEASE_SUBJECT_RE = re.compile(r"^chore\(release\):", re.I)

BUMP_ORDER = {"none": 0, "patch": 1, "minor": 2, "major": 3}

NOTES_GROUPS = (
    ("feat", "新功能"),
    ("fix", "修复"),
    ("perf", "性能"),
    ("test", "测试"),
    ("docs", "文档"),
    ("other", "其他"),
)


def git(repo: str | Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败：{proc.stderr.strip()}")
    return proc.stdout


def last_tag(repo: str | Path) -> str:
    """HEAD 可达的最近一个发版 tag（vMAJOR.MINOR.PATCH）；没有则返回空串。"""
    try:
        out = git(repo, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*")
    except RuntimeError:
        return ""
    return out.strip()


def read_version(repo: str | Path) -> str:
    rel, pattern = VERSION_TARGETS[2]
    text = (Path(repo) / rel).read_text(encoding="utf-8")
    match = pattern.search(text)
    if not match:
        raise RuntimeError(f"读不到版本号：{rel}")
    return match.group(2)


def bump_files(repo: str | Path, version: str) -> list[str]:
    """把三处版本号统一改写为 version，返回实际改动的文件列表。"""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"版本号格式应为 X.Y.Z：{version}")
    changed: list[str] = []
    for rel, pattern in VERSION_TARGETS:
        path = Path(repo) / rel
        text = path.read_text(encoding="utf-8")
        new_text, count = pattern.subn(lambda m: f"{m.group(1)}{version}{m.group(3)}", text, count=1)
        if count != 1:
            raise RuntimeError(f"未匹配到版本号：{rel}")
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            changed.append(rel)
    return changed


def list_commits(repo: str | Path, base: str = "", to: str = "HEAD") -> list[dict[str, str]]:
    """列出 base..to 的提交（base 为空则全量），跳过 chore(release) 版本提交。"""
    rev_range = f"{base}..{to}" if base else to
    out = git(repo, "log", "--pretty=format:%h%x1f%s", rev_range)
    commits: list[dict[str, str]] = []
    for line in out.splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition("\x1f")
        if RELEASE_SUBJECT_RE.match(subject):
            continue
        match = SUBJECT_RE.match(subject)
        ctype = match.group("type").lower() if match else "other"
        breaking = bool(match and match.group("bang"))
        commits.append(
            {
                "sha": sha,
                "subject": subject,
                "type": ctype if match else "other",
                "breaking": "1" if breaking else "",
            }
        )
    return commits


def parse_semver(version: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version.strip())
    if not match:
        raise ValueError(f"版本号格式应为 X.Y.Z：{version}")
    return tuple(int(x) for x in match.groups())  # type: ignore[return-value]


def decide_bump(commits: list[dict[str, str]], current: str) -> tuple[str, str]:
    """返回 (bump, reason)。bump ∈ none / patch / minor / major。"""
    major, _, _ = parse_semver(current)
    breaking = [c for c in commits if c.get("breaking")]
    feats = [c for c in commits if c["type"] == "feat"]
    fixes = [c for c in commits if c["type"] in ("fix", "perf")]

    if breaking:
        if major >= 1:
            return "major", f"检测到 {len(breaking)} 个破坏性变更提交"
        return "minor", f"检测到 {len(breaking)} 个破坏性变更提交（0.x 阶段按 minor 处理）"
    if feats:
        return "minor", f"检测到 {len(feats)} 个 feat 提交"
    if fixes:
        return "patch", f"检测到 {len(fixes)} 个 fix/perf 提交"
    return "none", "自上个 tag 以来没有 feat / fix / perf 提交"


def next_version(current: str, bump: str) -> str:
    major, minor, patch = parse_semver(current)
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    if bump == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if bump == "none":
        return current
    raise ValueError(f"未知 bump：{bump}")


def build_plan(repo: str | Path) -> dict[str, object]:
    current = read_version(repo)
    tag = last_tag(repo)
    commits = list_commits(repo, tag)
    bump, reason = decide_bump(commits, current)
    return {
        "current_version": current,
        "last_tag": tag,
        "commit_count": len(commits),
        "bump": bump,
        "reason": reason,
        "next_version": next_version(current, bump),
    }


def build_notes(repo: str | Path, base: str = "", to: str = "HEAD") -> str:
    commits = list_commits(repo, base, to)
    if not commits:
        return "无提交记录。\n"
    buckets: dict[str, list[str]] = {key: [] for key, _ in NOTES_GROUPS}
    known = {key for key, _ in NOTES_GROUPS if key != "other"}
    for c in commits:
        key = c["type"] if c["type"] in known else "other"
        buckets[key].append(f"- {c['subject']}（{c['sha']}）")
    lines: list[str] = []
    if base:
        lines.append(f"变更范围：`{base}` → `{to}`\n")
    for key, title in NOTES_GROUPS:
        if not buckets[key]:
            continue
        lines.append(f"### {title}\n")
        lines.extend(buckets[key])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=".", help="仓库路径，默认当前目录")

    parser = argparse.ArgumentParser(description="自动发版辅助（定版 / 改版本号 / 生成说明）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("plan", parents=[common], help="输出下一个版本计划（JSON）")

    bump_parser = sub.add_parser("bump", parents=[common], help="改写三处版本号")
    bump_parser.add_argument("--version", required=True)

    notes_parser = sub.add_parser("notes", parents=[common], help="生成 Release 说明（Markdown）")
    notes_parser.add_argument("--from", dest="base", default="")
    notes_parser.add_argument("--to", default="HEAD")

    args = parser.parse_args(argv)
    if args.command == "plan":
        print(json.dumps(build_plan(args.repo), ensure_ascii=False))
    elif args.command == "bump":
        changed = bump_files(args.repo, args.version)
        print(json.dumps({"version": args.version, "changed": changed}, ensure_ascii=False))
    elif args.command == "notes":
        sys.stdout.write(build_notes(args.repo, args.base, args.to))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())