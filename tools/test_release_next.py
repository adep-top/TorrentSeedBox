#!/usr/bin/env python3
"""tools/release_next.py 的独立自测（不依赖 pytest，临时 git 仓库跑真实 git 命令）。

运行：python3 tools/test_release_next.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_next  # noqa: E402

PYPROJECT = '[project]\nname = "demo"\nversion = "{version}"\n'
PACKAGE_JSON = '{{\n  "name": "demo-web",\n  "version": "{version}"\n}}\n'
INIT_PY = '"""demo"""\n\n__version__ = "{version}"\n'


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return proc.stdout


class ReleaseNextTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "t@example.com")
        _git(self.repo, "config", "user.name", "t")
        self._write_versions("0.2.1")
        self._commit("chore: init")
        _git(self.repo, "tag", "-a", "v0.2.1", "-m", "Release v0.2.1")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_versions(self, version: str) -> None:
        (self.repo / "service/web").mkdir(parents=True, exist_ok=True)
        (self.repo / "service/app").mkdir(parents=True, exist_ok=True)
        (self.repo / "service/pyproject.toml").write_text(PYPROJECT.format(version=version), encoding="utf-8")
        (self.repo / "service/web/package.json").write_text(PACKAGE_JSON.format(version=version), encoding="utf-8")
        (self.repo / "service/app/__init__.py").write_text(INIT_PY.format(version=version), encoding="utf-8")

    def _commit(self, subject: str) -> None:
        (self.repo / "note.txt").write_text(subject + "\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", subject)

    def test_docs_only_does_not_release(self) -> None:
        self._commit("docs(readme): 更新说明")
        self._commit("test(devices): 补夹具")
        plan = release_next.build_plan(self.repo)
        self.assertEqual(plan["bump"], "none")
        self.assertEqual(plan["next_version"], "0.2.1")
        self.assertEqual(plan["last_tag"], "v0.2.1")

    def test_fix_bumps_patch(self) -> None:
        self._commit("fix(console): 修复推送路径")
        plan = release_next.build_plan(self.repo)
        self.assertEqual(plan["bump"], "patch")
        self.assertEqual(plan["next_version"], "0.2.2")

    def test_perf_bumps_patch(self) -> None:
        self._commit("perf(service): 流式转换降内存")
        self.assertEqual(release_next.build_plan(self.repo)["bump"], "patch")

    def test_feat_bumps_minor(self) -> None:
        self._commit("fix(console): 小修")
        self._commit("feat(devices): 新增合集安装")
        self._commit("docs: 回填")
        plan = release_next.build_plan(self.repo)
        self.assertEqual(plan["bump"], "minor")
        self.assertEqual(plan["next_version"], "0.3.0")

    def test_breaking_on_zero_x_is_minor_and_on_one_x_is_major(self) -> None:
        self._commit("feat(api)!: 移除旧字段")
        plan = release_next.build_plan(self.repo)
        self.assertEqual(plan["bump"], "minor")
        self.assertEqual(plan["next_version"], "0.3.0")
        self.assertEqual(release_next.next_version("1.4.2", "major"), "2.0.0")
        self.assertEqual(release_next.next_version("1.4.2", "minor"), "1.5.0")
        self.assertEqual(release_next.next_version("1.4.2", "patch"), "1.4.3")

    def test_no_commits_since_tag_is_none(self) -> None:
        plan = release_next.build_plan(self.repo)
        self.assertEqual(plan["bump"], "none")
        self.assertEqual(plan["commit_count"], 0)

    def test_release_commit_itself_is_ignored(self) -> None:
        self._commit("chore(release): v0.2.2")
        self.assertEqual(release_next.build_plan(self.repo)["bump"], "none")

    def test_bump_rewrites_all_version_files(self) -> None:
        changed = release_next.bump_files(self.repo, "0.3.0")
        self.assertEqual(
            sorted(changed),
            ["service/app/__init__.py", "service/pyproject.toml", "service/web/package.json"],
        )
        self.assertEqual(release_next.read_version(self.repo), "0.3.0")
        # 重复执行幂等：无改动
        self.assertEqual(release_next.bump_files(self.repo, "0.3.0"), [])

    def test_notes_grouped_and_skip_release_commit(self) -> None:
        self._commit("feat(devices): 合集安装")
        self._commit("fix(service): 修复限流")
        self._commit("docs: 回填")
        self._commit("chore(release): v0.3.0")
        notes = release_next.build_notes(self.repo, "v0.2.1", "HEAD")
        self.assertIn("### 新功能", notes)
        self.assertIn("feat(devices): 合集安装", notes)
        self.assertIn("### 修复", notes)
        self.assertIn("fix(service): 修复限流", notes)
        self.assertIn("### 文档", notes)
        self.assertNotIn("chore(release)", notes)
        self.assertIn("v0.2.1", notes)

    def test_cli_plan_outputs_json(self) -> None:
        self._commit("feat(ci): 自动发版")
        out = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "release_next.py"), "plan", "--repo", str(self.repo)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        data = json.loads(out)
        self.assertEqual(data["next_version"], "0.3.0")


if __name__ == "__main__":
    unittest.main(verbosity=2)