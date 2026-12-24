#!/usr/bin/env python3
"""H2/H3 真机取证脚本（配合 tools/switch_local_lan.py 使用；设备只读、证据落仓库外 0600）。

前置：已执行 ``switch_local_lan.py start`` 且 ``switch`` 成功（设备已指向本机 dev 链路）。

子命令：
  h3   重启本机 dev 服务（清空进程内诊断日志缓存）→ 冷启动 ``diagnostic-pack?format=json&await_log=true``
       记录耗时/available/行数/字节/truncated/source/retried/脱敏残留 → 再跑一次热态对比 →
       ``POST log-refresh`` 202 异步计时到 success/failed。
  h2   触发 ``POST media-sync {"subdir": "2020", "limit": 50}``（可覆盖；``--subdir ""`` 为全量分片），
       轮询 ``GET media-sync`` 记录 progress 游标推进 → 归档条目字节/SHA-256 与设备源只读回比 →
       下载回取哈希 → 重复触发（无新增传输）→ ``cleanup confirmed:true``（仅删平台副本、设备源仍在）。

证据写到 ``<home>/evidence/``（0600，JSON + Markdown，不含 token）；输出只打印摘要。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import switch_local_lan as lan  # noqa: E402

RESIDUAL_PATTERNS = [
    r"tsbd_[A-Za-z0-9]{20,}",
    r"Bearer\s+[A-Za-z0-9._-]{10,}",
    r"password=[^\s&\"']{4,}",
    r"token=[A-Za-z0-9._-]{16,}",
]


def residual_secrets(text: str) -> int:
    return sum(len(re.findall(pat, text)) for pat in RESIDUAL_PATTERNS)


class Evidence:
    def __init__(self, home: Path, kind: str) -> None:
        self.home = home
        self.kind = kind
        self.data: dict = {"kind": kind, "started_at": int(time.time()), "device_id": "", "lan_ip": "", "base_url": ""}
        ensure = lan.ensure_dir(home / "evidence")
        self.dir = ensure

    def save(self) -> tuple[Path, Path]:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        self.data["finished_at"] = int(time.time())
        json_path = self.dir / f"{self.kind}-{stamp}.json"
        lan.write_secret_file(json_path, json.dumps(self.data, ensure_ascii=False, indent=2) + "\n")
        md_path = self.dir / f"{self.kind}-{stamp}.md"
        lan.write_secret_file(md_path, self._markdown())
        return json_path, md_path

    def _markdown(self) -> str:
        lines = [f"# {self.kind.upper()} 真机取证（{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}）", ""]
        lines.append(f"- device_id: `{self.data.get('device_id')}`；lan: `{self.data.get('lan_ip')}`；base: `{self.data.get('base_url')}`")
        for key, value in self.data.items():
            if key in ("kind", "started_at", "finished_at", "device_id", "lan_ip", "base_url"):
                continue
            lines.append(f"- {key}: `{json.dumps(value, ensure_ascii=False)}`")
        return "\n".join(lines) + "\n"


def _open_api(home: Path) -> tuple[lan.LocalApi, dict, str]:
    state = lan.load_state(home)
    device_id = str(state.get("device_id") or "")
    port = int(state.get("port") or lan.DEFAULT_PORT)
    kv = lan.load_kv(home / "env")
    api = lan.LocalApi(f"http://127.0.0.1:{port}", kv.get("TSB_ADMIN_PASSWORD", ""))
    if not api.healthz():
        raise lan.LanError(f"本机 dev 服务 {port} 未运行，先执行 switch_local_lan.py start", 1)
    api.login()
    return api, state, device_id


def _restart_dev_service(home: Path) -> None:
    """重启本机 dev 服务以清空进程内诊断日志缓存（冷启动前提）。"""
    lan.cmd_stop(argparse.Namespace(home=str(home), force=False))
    rc = lan.cmd_start(
        argparse.Namespace(home=str(home), lan_ip="", port=0, device_name=lan.DEFAULT_DEVICE_NAME, wait=40.0)
    )
    if rc != 0:
        raise lan.LanError("重启本机 dev 服务失败", 1)


def cmd_h3(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser()
    ev = Evidence(home, "h3")
    # 1) 冷启动：重启 dev 服务清空 diag_log_cache
    if not args.no_restart:
        lan.info("[h3] 重启本机 dev 服务清空进程内诊断日志缓存 …")
        _restart_dev_service(home)
        # 等服务重新就绪并登录
        api, state, device_id = _open_api(home)
    else:
        api, state, device_id = _open_api(home)
    if args.device_id:
        device_id = args.device_id
    if not device_id:
        raise lan.LanError("无 device_id（先 switch_local_lan.py start）", 1)
    ev.data.update({"device_id": device_id, "lan_ip": state.get("lan_ip", ""), "base_url": state.get("base_url", "")})

    def _log_section(body: bytes) -> dict:
        pack = json.loads(body.decode("utf-8"))
        sec = dict(pack.get("sections", {}).get("sys25_log") or {})
        lines = sec.get("tail_lines") or []
        sec["lines"] = len(lines)
        sec.pop("tail_lines", None)
        sec["residual_secrets"] = residual_secrets(body.decode("utf-8", errors="replace"))
        sec["warnings"] = pack.get("manifest", {}).get("warnings")
        return sec

    def _timing_fields(sec: dict) -> dict:
        """H3 新增：缓存/降级标记、逐轮 LS/GET 耗时与轮数（缺失侧留 None）。"""
        return {
            "cached": sec.get("cached"),
            "stale": sec.get("stale"),
            "fallback_reason": sec.get("fallback_reason"),
            "ls_ms": sec.get("ls_ms"),
            "get_ms": sec.get("get_ms"),
            "attempt_count": sec.get("attempt_count"),
            "attempts": sec.get("attempts"),
        }

    # 2) 冷启动 await_log=true
    t0 = time.perf_counter()
    code, body, dt = api.call(f"/api/devices/{device_id}/diagnostic-pack?format=json&await_log=true", timeout=150)
    cold = _log_section(body) if code == 200 else {"http": code, "body_head": body[:160].decode(errors="replace")}
    cold_row = {
        "http": code,
        "wall_ms": int(dt * 1000),
        "available": cold.get("available"),
        "reason": cold.get("reason"),
        "lines": cold.get("lines"),
        "tail_bytes": cold.get("tail_bytes"),
        "file_bytes": cold.get("file_bytes"),
        "truncated": cold.get("truncated"),
        "source": cold.get("source"),
        "retried": cold.get("retried"),
        "elapsed_ms": cold.get("elapsed_ms"),
        "residual_secrets": cold.get("residual_secrets"),
        **_timing_fields(cold),
    }
    ev.data["cold_await_log"] = cold_row
    lan.info(f"[h3] 冷启动 await_log=true：HTTP {code} wall={cold_row['wall_ms']}ms available={cold_row['available']} "
             f"reason={cold_row['reason']} lines={cold_row['lines']} tail_bytes={cold_row['tail_bytes']} "
             f"file_bytes={cold_row['file_bytes']} truncated={cold_row['truncated']} source={cold_row['source']} "
             f"retried={cold_row['retried']} cached={cold_row['cached']} stale={cold_row['stale']} "
             f"fallback_reason={cold_row['fallback_reason']} ls_ms={cold_row['ls_ms']} get_ms={cold_row['get_ms']} "
             f"attempt_count={cold_row['attempt_count']} elapsed_ms={cold_row['elapsed_ms']} residual={cold_row['residual_secrets']}")

    # 3) 热态复测
    code2, body2, dt2 = api.call(f"/api/devices/{device_id}/diagnostic-pack?format=json&await_log=true", timeout=150)
    warm = _log_section(body2) if code2 == 200 else {}
    warm_row = {
        "http": code2,
        "wall_ms": int(dt2 * 1000),
        "available": warm.get("available"),
        "reason": warm.get("reason"),
        "lines": warm.get("lines"),
        "tail_bytes": warm.get("tail_bytes"),
        "truncated": warm.get("truncated"),
        "source": warm.get("source"),
        "retried": warm.get("retried"),
        "elapsed_ms": warm.get("elapsed_ms"),
        "residual_secrets": warm.get("residual_secrets"),
        **_timing_fields(warm),
    }
    ev.data["warm_await_log"] = warm_row
    lan.info(f"[h3] 热态 await_log=true：HTTP {code2} wall={warm_row['wall_ms']}ms available={warm_row['available']} "
             f"lines={warm_row['lines']} retried={warm_row['retried']} cached={warm_row['cached']} "
             f"stale={warm_row['stale']} ls_ms={warm_row['ls_ms']} get_ms={warm_row['get_ms']} "
             f"attempt_count={warm_row['attempt_count']} elapsed_ms={warm_row['elapsed_ms']}")

    # 4) 快速导出（走缓存）
    code3, body3, dt3 = api.call(f"/api/devices/{device_id}/diagnostic-pack?format=json", timeout=60)
    fast = _log_section(body3) if code3 == 200 else {}
    fast_row = {
        "http": code3,
        "wall_ms": int(dt3 * 1000),
        "available": fast.get("available"),
        "lines": fast.get("lines"),
        "tail_bytes": fast.get("tail_bytes"),
        **_timing_fields(fast),
    }
    ev.data["fast_export"] = fast_row
    lan.info(f"[h3] 快速导出（无 await）：HTTP {code3} wall={fast_row['wall_ms']}ms available={fast_row['available']} "
             f"cached={fast_row['cached']} stale={fast_row['stale']} lines={fast_row['lines']}")

    # 5) 后台 log-refresh 202 异步计时
    r0 = time.perf_counter()
    code4, payload4, _ = api.json_call(f"/api/devices/{device_id}/diagnostic-pack/log-refresh", "POST", {}, timeout=30)
    status = {"status": "pending" if code4 in (202, 409) else "error", "http": code4}
    while code4 in (202, 409) and time.perf_counter() - r0 < float(args.refresh_timeout):
        time.sleep(1.0)
        c5, payload5, _ = api.json_call(f"/api/devices/{device_id}/diagnostic-pack/log-refresh", timeout=30)
        status = payload5 if c5 == 200 else status
        if isinstance(status, dict) and status.get("status") in ("success", "failed", "idle"):
            break
    refresh_elapsed_ms = int((time.perf_counter() - r0) * 1000)
    result = (status or {}).get("result") or {}
    refresh_row = {
        "post_http": code4,
        "status": (status or {}).get("status"),
        "wall_ms": refresh_elapsed_ms,
        "available": (status or {}).get("available"),
        "lines": len(result.get("tail_lines") or []) if isinstance(result, dict) else None,
        "tail_bytes": result.get("tail_bytes") if isinstance(result, dict) else None,
        "elapsed_ms": result.get("elapsed_ms") if isinstance(result, dict) else None,
        "reason": result.get("reason") if isinstance(result, dict) else None,
        "message": result.get("message") if isinstance(result, dict) else None,
        "ls_ms": result.get("ls_ms") if isinstance(result, dict) else None,
        "get_ms": result.get("get_ms") if isinstance(result, dict) else None,
        "attempt_count": result.get("attempt_count") if isinstance(result, dict) else None,
        "attempts": result.get("attempts") if isinstance(result, dict) else None,
    }
    ev.data["log_refresh"] = refresh_row
    lan.info(f"[h3] log-refresh：POST {code4} → status={refresh_row['status']} wall={refresh_elapsed_ms}ms "
             f"available={refresh_row['available']} lines={refresh_row['lines']} tail_bytes={refresh_row['tail_bytes']} "
             f"ls_ms={refresh_row['ls_ms']} get_ms={refresh_row['get_ms']} attempt_count={refresh_row['attempt_count']} "
             f"elapsed_ms={refresh_row['elapsed_ms']} reason={refresh_row['reason']}")

    ev.data["cold_success_first_try"] = bool(cold_row.get("available"))
    json_path, md_path = ev.save()
    lan.info(f"[h3] 证据已写入：{json_path} / {md_path}")
    return 0 if cold_row.get("available") else 4


def _wait_terminal(api: lan.LocalApi, device_id: str, timeout: float, *, poll: float = 1.5) -> tuple[dict, list[dict]]:
    """轮询 media-sync 到终态（done/failed），返回 (最后状态, progress 变化快照)。"""
    t0 = time.time()
    snaps: list[dict] = []
    last: dict = {}
    last_sig = None
    while time.time() - t0 < timeout:
        code, st, _ = api.json_call(f"/api/devices/{device_id}/media-sync", timeout=30)
        if code != 200:
            time.sleep(poll)
            continue
        last = st
        prog = st.get("progress") or {}
        sig = (st.get("state"), prog.get("stage"), prog.get("dirs_enumerated"), prog.get("dirs_queued"),
               prog.get("current_subdir"), prog.get("files_seen"), prog.get("files_pulled"), prog.get("bytes_pulled"))
        if sig != last_sig:
            last_sig = sig
            snaps.append({
                "t_ms": int((time.time() - t0) * 1000),
                "state": st.get("state"),
                "stage": prog.get("stage"),
                "dirs_enumerated": prog.get("dirs_enumerated"),
                "dirs_queued": prog.get("dirs_queued"),
                "current_subdir": prog.get("current_subdir"),
                "files_seen": prog.get("files_seen"),
                "files_pulled": prog.get("files_pulled"),
                "bytes_pulled": prog.get("bytes_pulled"),
                "cursor": prog.get("cursor"),
                "elapsed_sec": prog.get("elapsed_sec"),
                "dead_dirs": prog.get("dead_dirs"),
                "failed_dirs": prog.get("failed_dirs"),
            })
        if st.get("state") in ("done", "failed", "cleared", "idle") and not st.get("pending_count") and not st.get("queued"):
            return st, snaps
        time.sleep(poll)
    return last, snaps


def _device_transfer_count(api: lan.LocalApi, device_id: str) -> int | None:
    code, payload, _ = api.json_call(f"/api/devices/{device_id}/transfers", timeout=30)
    if code != 200:
        return None
    return len(payload.get("items") or [])


def cmd_h2(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser()
    api, state, device_id = _open_api(home)
    if args.device_id:
        device_id = args.device_id
    if not device_id:
        raise lan.LanError("无 device_id（先 switch_local_lan.py start）", 1)
    ev = Evidence(home, "h2")
    ev.data.update({"device_id": device_id, "lan_ip": state.get("lan_ip", ""), "base_url": state.get("base_url", ""),
                    "subdir": args.subdir, "limit": args.limit})
    subdir = args.subdir
    limit = int(args.limit)

    code, pre, _ = api.json_call(f"/api/devices/{device_id}/media-sync", timeout=30)
    pre_tx = _device_transfer_count(api, device_id)
    lan.info(f"[h2] 触发前：state={pre.get('state')} items={len(pre.get('items') or [])} transfers={pre_tx}")

    t0 = time.perf_counter()
    post_code, post, _ = api.json_call(f"/api/devices/{device_id}/media-sync", "POST", {"subdir": subdir, "limit": limit}, timeout=30)
    if post_code != 202:
        raise lan.LanError(f"触发同步失败：HTTP {post_code} {str(post)[:160]}", 1)
    final, snaps = _wait_terminal(api, device_id, float(args.max_wait))
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    prog = final.get("progress") or {}
    items = final.get("items") or []
    counts: dict[str, int] = {}
    for item in items:
        counts[item.get("state", "?")] = counts.get(item.get("state", "?"), 0) + 1
    synced = [i for i in items if i.get("state") == "synced"]
    sync_row = {
        "post_http": post_code,
        "terminal_state": final.get("state"),
        "error": final.get("error"),
        "wall_ms": elapsed_ms,
        "item_counts": counts,
        "synced_files": len(synced),
        "synced_bytes": sum(int(i.get("size") or 0) for i in synced),
        "total_bytes": final.get("total_bytes"),
        "album_root": final.get("album_root"),
        "album_roots": final.get("album_roots"),
        "album_unavailable": (final.get("summary") or {}).get("album_unavailable"),
        "progress": {
            "stage": prog.get("stage"),
            "dirs_enumerated": prog.get("dirs_enumerated"),
            "dirs_queued": prog.get("dirs_queued"),
            "current_subdir": prog.get("current_subdir"),
            "files_seen": prog.get("files_seen"),
            "files_pulled": prog.get("files_pulled"),
            "bytes_pulled": prog.get("bytes_pulled"),
            "dead_dirs": prog.get("dead_dirs"),
            "failed_dirs": prog.get("failed_dirs"),
            "cursor": prog.get("cursor"),
            "elapsed_sec": prog.get("elapsed_sec"),
        },
        "progress_snapshots": snaps,
    }
    ev.data["sync"] = sync_row
    lan.info(f"[h2] 同步终态：state={final.get('state')} wall={elapsed_ms}ms counts={counts} synced={len(synced)} "
             f"bytes={sync_row['synced_bytes']} progress={json.dumps(sync_row['progress'], ensure_ascii=False)}")
    if final.get("error"):
        lan.info(f"[h2] error={final.get('error')}")

    # 归档核对：下载回取哈希 vs 库内记录 vs 设备源只读回比
    checks: list[dict] = []
    for item in synced[: int(args.max_verify)]:
        rec = {
            "id": item.get("id"),
            "file_name": item.get("file_name"),
            "rel_path": item.get("rel_path"),
            "source_path": item.get("source_path"),
            "size": item.get("size"),
            "sha256_record": item.get("sha256"),
        }
        dcode, dbody, ddt = api.call(f"/api/devices/{device_id}/media-sync/items/{item.get('id')}/download", timeout=120)
        rec["download_http"] = dcode
        rec["download_ms"] = int(ddt * 1000)
        rec["download_bytes"] = len(dbody)
        rec["download_sha256"] = hashlib.sha256(dbody).hexdigest()
        rec["download_hash_equals_record"] = rec["download_sha256"] == rec["sha256_record"]
        rec["download_size_equals_record"] = len(dbody) == int(item.get("size") or 0)
        try:
            src = lan.console_get(str(item.get("source_path") or ""), timeout=90)
            rec["device_source_bytes"] = len(src)
            rec["device_source_sha256"] = hashlib.sha256(src).hexdigest()
            rec["device_source_equals_record"] = rec["device_source_sha256"] == rec["sha256_record"] and len(src) == int(item.get("size") or 0)
        except lan.ConsoleError as exc:
            rec["device_source_error"] = str(exc)[:120]
        checks.append(rec)
        lan.info(f"[h2] 归档核对 #{rec['id']} {rec['file_name']} size={rec['size']} sha={str(rec['sha256_record'])[:16]}… "
                 f"download_ok={rec['download_hash_equals_record']} source_ok={rec.get('device_source_equals_record')} "
                 f"({rec.get('device_source_error', '')})")
    ev.data["archive_checks"] = checks

    # 去重：同参数再触发一次，应无新增传输
    dedup: dict = {}
    if args.dedup:
        tx_before = _device_transfer_count(api, device_id)
        ev_before = len(synced)
        post2, st2, _ = api.json_call(f"/api/devices/{device_id}/media-sync", "POST", {"subdir": subdir, "limit": limit}, timeout=30)
        final2, snaps2 = _wait_terminal(api, device_id, float(args.max_wait))
        tx_after = _device_transfer_count(api, device_id)
        synced2 = [i for i in final2.get("items") or [] if i.get("state") == "synced"]
        dedup = {
            "post_http": post2,
            "terminal_state": final2.get("state"),
            "wall_ms_snaps": snaps2[-1]["t_ms"] if snaps2 else 0,
            "album_root": final2.get("album_root"),
            "transfers_before": tx_before,
            "transfers_after": tx_after,
            "new_transfers": (tx_after - tx_before) if (tx_before is not None and tx_after is not None) else None,
            "synced_before": ev_before,
            "synced_after": len(synced2),
            "progress": final2.get("progress"),
        }
        ev.data["dedup"] = dedup
        lan.info(f"[h2] 重复触发：state={final2.get('state')} transfers {tx_before}→{tx_after}（新增 {dedup['new_transfers']}） "
                 f"synced {ev_before}→{len(synced2)}")

    # 设备源文件仍存在（清理前后都核对）
    def _source_still_ok() -> bool:
        for item in synced[: int(args.max_verify)]:
            try:
                src = lan.console_get(str(item.get("source_path") or ""), timeout=90)
            except lan.ConsoleError:
                return False
            if hashlib.sha256(src).hexdigest() != item.get("sha256"):
                return False
        return True

    if args.cleanup and synced:
        pre_clean_source_ok = _source_still_ok()
        ccode, clean, _ = api.json_call(f"/api/devices/{device_id}/media-sync/cleanup", "POST", {"confirmed": True}, timeout=60)
        ccode2, stat, _ = api.json_call(f"/api/devices/{device_id}/media-sync", timeout=30)
        post_clean_source_ok = _source_still_ok()
        clean_row = {
            "http": ccode,
            "response": clean,
            "state_after": stat.get("state"),
            "items_after": len(stat.get("items") or []),
            "total_bytes_after": stat.get("total_bytes"),
            "device_source_ok_before_cleanup": pre_clean_source_ok,
            "device_source_ok_after_cleanup": post_clean_source_ok,
        }
        ev.data["cleanup"] = clean_row
        lan.info(f"[h2] cleanup：HTTP {ccode} {json.dumps(clean, ensure_ascii=False)} → state={stat.get('state')} "
                 f"items={len(stat.get('items') or [])} total_bytes={stat.get('total_bytes')} "
                 f"设备源仍在={post_clean_source_ok}（清理前 {pre_clean_source_ok}）")

    ev.data["all_ok"] = bool(
        final.get("state") == "done"
        and checks
        and all(c.get("download_hash_equals_record") and c.get("device_source_equals_record") for c in checks)
        and (not dedup or dedup.get("new_transfers") in (0, None))
        and (not ev.data.get("cleanup") or (ev.data["cleanup"].get("device_source_ok_after_cleanup") and ev.data["cleanup"].get("items_after") == 0))
    )
    json_path, md_path = ev.save()
    lan.info(f"[h2] 证据已写入：{json_path} / {md_path}  all_ok={ev.data['all_ok']}")
    return 0 if ev.data["all_ok"] else 4


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="H2/H3 真机取证（配合 switch_local_lan.py）")
    ap.add_argument("--home", default=str(lan.DEFAULT_HOME), help="状态目录（默认 ~/.tsb-local-lan）")
    sub = ap.add_subparsers(dest="command", required=True)

    p_h3 = sub.add_parser("h3", help="H3：冷启动 await_log 取证 + log-refresh 异步计时")
    p_h3.add_argument("--device-id", default="", help="dev 设备 ID（默认读 state.json）")
    p_h3.add_argument("--no-restart", action="store_true", help="不重启 dev 服务（不清缓存，仅测热态/刷新）")
    p_h3.add_argument("--refresh-timeout", type=float, default=75.0, help="等待 log-refresh 完成秒数")
    p_h3.set_defaults(func=cmd_h3)

    p_h2 = sub.add_parser("h2", help="H2：分层枚举素材同步取证（某年多个月/全量）")
    p_h2.add_argument("--device-id", default="", help="dev 设备 ID（默认读 state.json）")
    p_h2.add_argument("--subdir", default="2020", help='相对相册根的 subdir（默认 "2020"；"" 为全量分片同步）')
    p_h2.add_argument("--limit", type=int, default=50, help="单轮文件数上限（默认 50）")
    p_h2.add_argument("--max-wait", type=float, default=900.0, help="等待同步终态秒数")
    p_h2.add_argument("--max-verify", type=int, default=20, help="最多核对多少个归档文件（默认 20）")
    p_h2.add_argument("--no-dedup", dest="dedup", action="store_false", help="跳过重复触发去重校验")
    p_h2.add_argument("--no-cleanup", dest="cleanup", action="store_false", help="跳过 cleanup 清理平台副本")
    p_h2.set_defaults(func=cmd_h2)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except lan.LanError as exc:
        lan.info(f"[{args.command}] 错误：{exc}")
        return exc.code
    except KeyboardInterrupt:
        lan.info(f"[{args.command}] 已中断")
        return 130


if __name__ == "__main__":
    sys.exit(main())