"""S3 文档一致性校验脚本单测（tools/check_docs_consistency.py）。

守卫：docs 与代码注册项之间不得出现新的文档漂移；已知的代码登记缺口
（4 个 automation.retry_* 键未进 db.py 种子）只报告、不补写，变更须显式更新本断言。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools"))

import check_docs_consistency as checker  # noqa: E402

KNOWN_SEED_GAP_KEYS = {
    "automation.retry_actions",
    "automation.retry_devices",
    "automation.retry_max_concurrent",
    "automation.retry_window_sec",
}


def test_no_doc_drift_on_repo() -> None:
    report = checker.run_checks()
    assert report.doc_drift == [], "存在文档漂移：" + "\n".join(report.doc_drift)


def test_code_gap_matches_known_seed_gap() -> None:
    report = checker.run_checks()
    gap_keys = {line.split("`")[1] for line in report.code_gap}
    assert gap_keys == KNOWN_SEED_GAP_KEYS


def test_migrations_and_routes_aligned() -> None:
    report = checker.run_checks()
    migs = checker._code_migrations()
    assert len(migs) == 36
    routes = checker._code_routes()
    assert len(routes) >= 100
    # INFO 汇总里迁移条数与路由条数应是实数，不允许脚本静默空跑
    assert report.counts["info"] >= 3


def test_norm_path_normalizes_placeholders() -> None:
    assert checker._norm_path("/api/devices/{device_id}/transfers") == "/api/devices/{}/transfers"
    assert checker._norm_path("/api/shares/{id}?limit=10") == "/api/shares/{}"


def test_clean_key_filters_file_names() -> None:
    assert checker._clean_key("auth.py") is None
    assert checker._clean_key("notify.sh") is None
    assert checker._clean_key("backup.enabled") == "backup.enabled"
