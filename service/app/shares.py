"""分享链接（M1：S5 最小）：创建/撤销、公开元数据与文件列表、安全的单文件下载（Range/If-Range）。

- 分享令牌为 128 bit+ URL 安全随机串；页面地址稳定为 `<TSB_PUBLIC_BASE_URL>/s/{token}`；
- `direct_url` 由请求携带的 `X-Adep-Direct-Base` 短签名头动态拼出（无效/缺失为空，
  页面下载链接回退相对 `/s/{token}/...`）；
- 撤销/过期/耗尽分别返回 404/410；
- 可选访问密码（PBKDF2-SHA256 存 hash；验证成功后种仅分享路径作用域的 HttpOnly Cookie，
  Cookie 值由网关共享密钥 + 令牌 + 密码 hash HMAC 派生）；单分享限速（字节/秒，0 跟随全局，
  与全局同时开启时取较小值）。
"""

from __future__ import annotations

import email.utils
import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .auth import verify_direct_base
from .config import Settings
from .db import connect, read_setting
from .errors import ApiError
from .passwords import hash_password, verify_password
from .tasks import TaskService

_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MAX_SHARE_DAYS = 3650
_MAX_SHARE_DOWNLOADS = 1_000_000_000
_MAX_SHARE_LIMIT_BPS = 1_000_000_000
_MAX_SHARE_PASSWORD_LEN = 128
_MAX_SHARE_CONCURRENT = 1_000
_PASSWORD_MAX_ATTEMPTS = 5
_PASSWORD_LOCK_WINDOW_SEC = 600
_RANGE_PATTERN = re.compile(r"^(?P<start>\d*)-(?P<end>\d*)$")


@dataclass(frozen=True)
class DownloadPlan:
    status: int
    headers: dict[str, str]
    path: Path
    start: int
    end: int
    length: int
    share_id: int
    token: str
    download_limit: int = 0


def _now() -> int:
    return int(time.time())


def hash_share_password(password: str) -> str:
    """分享访问密码哈希（与管理员密码共用 PBKDF2-HMAC-SHA256 实现）。"""
    return hash_password(password)


def verify_share_password(password: str, encoded: str) -> bool:
    return verify_password(password, encoded)


def share_cookie_name(token: str) -> str:
    """每分享独立 Cookie 名（不泄露令牌明文；与 Path=/s/{token} 配合）。"""
    return "tsb_s_" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _quote_path(path: str) -> str:
    from urllib.parse import quote

    return "/".join(quote(part, safe="") for part in path.split("/"))


class ShareService:
    def __init__(self, settings: Settings, tasks: TaskService) -> None:
        self.settings = settings
        self.tasks = tasks
        # 分享密码失败尝试的内存计数：token -> 失败时间戳列表（窗口外自动清理）
        self._pwd_attempts: dict[str, list[int]] = {}
        # 当前在下载会话计数：token -> 活跃下载数（与密码尝试同为内存口径，单 Worker 有效）
        self._active: dict[str, int] = {}

    def _connect(self):  # type: ignore[no-untyped-def]
        return connect(self.settings.db_path)

    def direct_base_for(self, headers: Mapping[str, str]) -> str | None:
        if self.settings.auth_mode != "gateway":
            return None
        return verify_direct_base(
            headers=headers,
            secret=self.settings.gateway_secret,
            max_skew_sec=self.settings.gateway_max_skew_sec,
        )

    def _share_status(self, row: Mapping[str, Any], now: int | None = None) -> str:
        current = _now() if now is None else now
        if not bool(row["enabled"]):
            return "revoked"
        expires_at = row["expires_at"]
        if expires_at is not None and current > int(expires_at):
            return "expired"
        max_downloads = row["max_downloads"]
        if max_downloads is not None and int(row["download_count"] or 0) >= int(max_downloads):
            return "exhausted"
        return "active"

    def _view(
        self,
        row: Mapping[str, Any],
        *,
        task_title: str | None = None,
        direct_base: str | None = None,
    ) -> dict[str, Any]:
        token = str(row["token"])
        page_url = f"{self.settings.public_base_url.rstrip('/')}/s/{token}"
        direct_url = f"{direct_base}/s/{token}" if direct_base else ""
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "task_title": task_title,
            "token": token,
            "page_url": page_url,
            "direct_url": direct_url,
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "max_downloads": row["max_downloads"],
            "download_limit": int(row["download_limit"] or 0),
            "max_concurrent": int(row["max_concurrent"] or 0),
            "download_count": int(row["download_count"] or 0),
            "traffic_bytes": int(row["traffic_bytes"] or 0),
            "password_required": bool(row["password_hash"]),
            "enabled": bool(row["enabled"]),
            "status": self._share_status(row),
            "last_access_at": row["last_access_at"],
        }

    # —— 管理 API ——

    def create_share(
        self,
        task_id: int,
        payload: Mapping[str, Any],
        headers: Mapping[str, str],
    ) -> dict[str, Any]:
        expires_in_days = payload.get("expires_in_days")
        max_downloads = payload.get("max_downloads")
        password = payload.get("password")
        expires_at: int | None = None
        if expires_in_days is None:
            conn = self._connect()
            try:
                default_days = read_setting(conn, "share.default_expire_days")
            finally:
                conn.close()
            try:
                default_days_int = int(default_days) if default_days is not None else 0
            except (TypeError, ValueError):
                default_days_int = 0
            if 0 < default_days_int <= _MAX_SHARE_DAYS:
                expires_in_days = default_days_int
        if expires_in_days is not None:
            if (
                isinstance(expires_in_days, bool)
                or not isinstance(expires_in_days, int)
                or expires_in_days < 0
                or expires_in_days > _MAX_SHARE_DAYS
            ):
                raise ApiError(
                    400, "TSB_INVALID_REQUEST", f"expires_in_days 须为 0~{_MAX_SHARE_DAYS} 的整数（0 表示永久）"
                )
            if expires_in_days > 0:
                expires_at = _now() + expires_in_days * 86400
        if max_downloads is not None and (
            isinstance(max_downloads, bool)
            or not isinstance(max_downloads, int)
            or max_downloads < 1
            or max_downloads > _MAX_SHARE_DOWNLOADS
        ):
            raise ApiError(
                400, "TSB_INVALID_REQUEST", f"max_downloads 须为 1~{_MAX_SHARE_DOWNLOADS} 的整数"
            )
        password_hash: str | None = None
        if password not in (None, ""):
            if not isinstance(password, str) or len(password) > _MAX_SHARE_PASSWORD_LEN:
                raise ApiError(
                    400,
                    "TSB_INVALID_REQUEST",
                    f"password 须为 1~{_MAX_SHARE_PASSWORD_LEN} 字符的字符串",
                )
            password_hash = hash_share_password(password)
        download_limit = payload.get("download_limit")
        if download_limit is None:
            download_limit = 0
        if (
            isinstance(download_limit, bool)
            or not isinstance(download_limit, int)
            or download_limit < 0
            or download_limit > _MAX_SHARE_LIMIT_BPS
        ):
            raise ApiError(
                400,
                "TSB_INVALID_REQUEST",
                f"download_limit 须为 0~{_MAX_SHARE_LIMIT_BPS} 的整数（字节/秒，0 跟随全局）",
            )
        max_concurrent = payload.get("max_concurrent")
        if max_concurrent is None:
            max_concurrent = 0
        if (
            isinstance(max_concurrent, bool)
            or not isinstance(max_concurrent, int)
            or max_concurrent < 0
            or max_concurrent > _MAX_SHARE_CONCURRENT
        ):
            raise ApiError(
                400,
                "TSB_INVALID_REQUEST",
                f"max_concurrent 须为 0~{_MAX_SHARE_CONCURRENT} 的整数（0 跟随全局并发上限）",
            )
        conn = self._connect()
        try:
            task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if task is None:
                raise ApiError(404, "TSB_TASK_NOT_FOUND", "任务不存在")
            token = ""
            for _ in range(5):
                candidate = secrets.token_urlsafe(24)
                if not _TOKEN_PATTERN.fullmatch(candidate):
                    continue
                if conn.execute("SELECT 1 FROM share_links WHERE token = ?", (candidate,)).fetchone() is None:
                    token = candidate
                    break
            if token == "":
                raise ApiError(500, "TSB_SHARE_TOKEN_ERROR", "生成分享令牌失败")
            now = _now()
            cursor = conn.execute(
                "INSERT INTO share_links "
                "(task_id, token, created_at, expires_at, max_downloads, password_hash, download_limit, max_concurrent) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (task_id, token, now, expires_at, max_downloads, password_hash, download_limit, max_concurrent),
            )
            share_id = int(cursor.lastrowid)
            conn.execute("UPDATE tasks SET share_enabled = 1, updated_at = ? WHERE id = ?", (now, task_id))
            row = conn.execute("SELECT * FROM share_links WHERE id = ?", (share_id,)).fetchone()
            return self._view(
                row,
                task_title=str(task["title"] or task["btih"]),
                direct_base=self.direct_base_for(headers),
            )
        finally:
            conn.close()

    def list_shares(self, headers: Mapping[str, str]) -> list[dict[str, Any]]:
        direct_base = self.direct_base_for(headers)
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT s.*, t.title AS task_title, t.btih AS task_btih FROM share_links s "
                "LEFT JOIN tasks t ON t.id = s.task_id ORDER BY s.id DESC"
            ).fetchall()
            return [
                self._view(
                    row,
                    task_title=str(row["task_title"] or row["task_btih"] or ""),
                    direct_base=direct_base,
                )
                for row in rows
            ]
        finally:
            conn.close()

    def revoke_share(self, share_id: int, headers: Mapping[str, str]) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM share_links WHERE id = ?", (share_id,)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_SHARE_NOT_FOUND", "分享不存在")
            conn.execute("UPDATE share_links SET enabled = 0 WHERE id = ?", (share_id,))
            now = _now()
            conn.execute(
                "UPDATE tasks SET share_enabled = CASE WHEN EXISTS ("
                "SELECT 1 FROM share_links WHERE task_id = ? AND enabled = 1 "
                "AND (expires_at IS NULL OR expires_at > ?) AND (max_downloads IS NULL OR download_count < max_downloads)"
                ") THEN 1 ELSE 0 END, updated_at = ? WHERE id = ?",
                (row["task_id"], now, now, row["task_id"]),
            )
            updated = conn.execute("SELECT * FROM share_links WHERE id = ?", (share_id,)).fetchone()
            task = conn.execute("SELECT title, btih FROM tasks WHERE id = ?", (row["task_id"],)).fetchone()
            title = str(task["title"] or task["btih"]) if task is not None else None
            return self._view(
                updated,
                task_title=title,
                direct_base=self.direct_base_for(headers),
            )
        finally:
            conn.close()

    # —— 公开访问 ——

    def share_cookie_value(self, token: str, password_hash: str) -> str:
        message = f"share-auth:v1:{token}:{password_hash}".encode()
        return hmac.new(
            self.settings.app_secret.encode("utf-8"), message, hashlib.sha256
        ).hexdigest()

    def share_password_verified(
        self, share: Mapping[str, Any], cookies: Mapping[str, str] | None
    ) -> bool:
        """无密码分享恒通过；有密码时校验请求 Cookie 是否与当前令牌+密码 hash 匹配。"""
        password_hash = share.get("password_hash")
        if not password_hash:
            return True
        token = str(share["token"])
        supplied = (cookies or {}).get(share_cookie_name(token))
        if not supplied:
            return False
        expected = self.share_cookie_value(token, str(password_hash))
        return hmac.compare_digest(str(supplied), expected)

    def verify_share_password(self, share: Mapping[str, Any], password: Any) -> bool:
        stored = share.get("password_hash")
        if not stored:
            return True
        if not isinstance(password, str) or password == "":
            return False
        return verify_share_password(password, str(stored))

    def _pwd_prune(self, token: str) -> list[int]:
        """剔除锁定窗口之外的失败记录，返回窗口内剩余时间戳。"""
        cutoff = _now() - _PASSWORD_LOCK_WINDOW_SEC
        attempts = [t for t in self._pwd_attempts.get(token, []) if t >= cutoff]
        self._pwd_attempts[token] = attempts
        return attempts

    def pwd_is_locked(self, token: str) -> bool:
        """窗口内失败次数达到阈值即锁定，拒绝继续尝试。"""
        return len(self._pwd_prune(token)) >= _PASSWORD_MAX_ATTEMPTS

    def pwd_record_failure(self, token: str) -> None:
        attempts = self._pwd_prune(token)
        attempts.append(_now())
        self._pwd_attempts[token] = attempts

    def pwd_reset(self, token: str) -> None:
        """验证成功后清空该分享的失败计数。"""
        self._pwd_attempts.pop(token, None)

    def effective_download_limit(self, share: Mapping[str, Any]) -> int:
        """下载流限速：全局与单分享均为 0 时不限；仅一个非零用该值；都非零取较小值。"""
        global_limit = self.global_download_limit()
        try:
            share_limit = max(0, int(share.get("download_limit") or 0))
        except (TypeError, ValueError):
            share_limit = 0
        if global_limit > 0 and share_limit > 0:
            return min(global_limit, share_limit)
        return max(global_limit, share_limit)

    def global_max_concurrent(self) -> int:
        """全局下载并发上限（0 = 不限）。"""
        conn = self._connect()
        try:
            value = read_setting(conn, "share.max_concurrent_downloads")
        finally:
            conn.close()
        try:
            return max(0, min(_MAX_SHARE_CONCURRENT, int(value or 0)))
        except (TypeError, ValueError):
            return 0

    def effective_max_concurrent(self, share: Mapping[str, Any]) -> int:
        """单分享并发上限：分享列非 0 用它，否则跟随全局；都为 0 表示不限。"""
        try:
            share_limit = max(0, int(share.get("max_concurrent") or 0))
        except (TypeError, ValueError):
            share_limit = 0
        if share_limit > 0:
            return min(_MAX_SHARE_CONCURRENT, share_limit)
        return self.global_max_concurrent()

    def try_acquire(self, share: Mapping[str, Any]) -> bool:
        """占用一个下载并发槽；上限为 0（不限）时恒成功。返回是否成功。"""
        token = str(share["token"])
        limit = self.effective_max_concurrent(share)
        current = self._active.get(token, 0)
        if limit > 0 and current >= limit:
            return False
        self._active[token] = current + 1
        return True

    def release(self, token: str) -> None:
        """释放一个下载并发槽；归零后清理键，避免内存累积。"""
        current = self._active.get(token, 0)
        if current <= 1:
            self._active.pop(token, None)
        else:
            self._active[token] = current - 1

    def active_downloads(self, token: str) -> int:
        """诊断/测试用：当前活跃下载会话数。"""
        return self._active.get(token, 0)

    def resolve_share(self, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if not _TOKEN_PATTERN.fullmatch(token):
            raise ApiError(404, "TSB_SHARE_NOT_FOUND", "分享不存在")
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM share_links WHERE token = ?", (token,)).fetchone()
            if row is None or not bool(row["enabled"]):
                raise ApiError(404, "TSB_SHARE_NOT_FOUND", "分享不存在或已撤销")
            now = _now()
            if row["expires_at"] is not None and now > int(row["expires_at"]):
                raise ApiError(410, "TSB_SHARE_EXPIRED", "分享已过期")
            if row["max_downloads"] is not None and int(row["download_count"] or 0) >= int(row["max_downloads"]):
                raise ApiError(410, "TSB_SHARE_EXHAUSTED", "分享下载次数已用完")
            task = conn.execute("SELECT * FROM tasks WHERE id = ?", (row["task_id"],)).fetchone()
            if task is None:
                raise ApiError(404, "TSB_SHARE_NOT_FOUND", "分享对应的任务不存在")
            return dict(row), dict(task)
        finally:
            conn.close()

    def list_task_files(self, task: Mapping[str, Any]) -> list[dict[str, Any]]:
        btih = str(task["btih"])
        engine_files = self.tasks.engine.files(btih)
        if engine_files:
            return [
                {"path": item.path, "size": int(item.size)}
                for item in engine_files
                if self._safe_relative(item.path) is not None
            ]
        directory = self.tasks.save_dir(task)
        if not directory.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for candidate in sorted(directory.rglob("*")):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            relative = candidate.relative_to(directory).as_posix()
            if self._safe_relative(relative) is None:
                continue
            try:
                size = candidate.stat().st_size
            except OSError:
                continue
            entries.append({"path": relative, "size": size})
            if len(entries) >= 5000:
                break
        return entries

    def _safe_relative(self, raw: str) -> str | None:
        if not isinstance(raw, str) or raw == "" or "\x00" in raw or "\\" in raw:
            return None
        if raw.startswith("/"):
            return None
        parts = raw.split("/")
        if any(part in ("", ".", "..") for part in parts):
            return None
        return raw

    def resolve_download_path(self, task: Mapping[str, Any], raw_path: str) -> Path:
        relative = self._safe_relative(raw_path)
        if relative is None:
            raise ApiError(400, "TSB_INVALID_PATH", "下载路径非法")
        directory = self.tasks.save_dir(task)
        candidate = (directory / relative).resolve(strict=False)
        if directory.resolve() not in candidate.parents:
            raise ApiError(400, "TSB_INVALID_PATH", "下载路径越界")
        if not candidate.is_file():
            raise ApiError(404, "TSB_SHARE_FILE_NOT_FOUND", "文件不存在")
        return candidate

    def build_download_plan(
        self,
        token: str,
        raw_path: str,
        headers: Mapping[str, str],
        *,
        count_download: bool,
        cookies: Mapping[str, str] | None = None,
    ) -> DownloadPlan:
        share, task = self.resolve_share(token)
        if not self.share_password_verified(share, cookies):
            raise ApiError(
                401,
                "TSB_SHARE_PASSWORD_REQUIRED",
                "该分享需要访问密码，请先打开分享页输入密码",
            )
        # 下载会话占用并发槽（HEAD / 列表探测不占）；超限拒绝，避免单分享打满出口带宽。
        acquired = False
        if count_download:
            if not self.try_acquire(share):
                raise ApiError(
                    429,
                    "TSB_SHARE_CONCURRENCY_LIMIT",
                    "该分享下载并发已满，请稍后再试",
                )
            acquired = True
        try:
            file_path = self.resolve_download_path(task, raw_path)
            stat = file_path.stat()
            size = stat.st_size
            etag = f'"{size:x}-{stat.st_mtime_ns:x}"'
            last_modified = email.utils.formatdate(stat.st_mtime, usegmt=True)
            filename = file_path.name

            range_header = self._header(headers, "range")
            if_range = self._header(headers, "if-range")
            use_range = range_header is not None
            if use_range and if_range is not None and if_range.strip() != etag and if_range.strip() != last_modified:
                use_range = False
            start, end, partial = 0, size - 1, False
            if use_range and range_header is not None:
                parsed = self._parse_range(range_header, size)
                if parsed == "unsatisfiable":
                    raise ApiError(
                        416,
                        "TSB_RANGE_NOT_SATISFIABLE",
                        "请求范围无法满足",
                        headers={"Content-Range": f"bytes */{size}"},
                    )
                if parsed is not None:
                    start, end = parsed
                    partial = True
            length = 0 if size == 0 else max(0, end - start + 1)
            base_headers = {
                "Accept-Ranges": "bytes",
                "ETag": etag,
                "Last-Modified": last_modified,
                "Content-Type": "application/octet-stream",
                "Content-Disposition": f"attachment; filename*=UTF-8''{_quote_filename(filename)}",
                "Cache-Control": "no-store",
                "Content-Length": str(length),
            }
            if partial:
                base_headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            if count_download:
                self.record_download_start(int(share["id"]), int(task["id"]), size=0)
            return DownloadPlan(
                status=206 if partial else 200,
                headers=base_headers,
                path=file_path,
                start=start,
                end=end,
                length=length,
                share_id=int(share["id"]),
                token=token,
                download_limit=self.effective_download_limit(share),
            )
        except Exception:
            if acquired:
                self.release(token)
            raise

    def _header(self, headers: Mapping[str, str], name: str) -> str | None:
        value = headers.get(name)
        if value is not None:
            return value
        lowered = name.lower()
        for key, candidate in headers.items():
            if key.lower() == lowered:
                return candidate
        return None

    def _parse_range(self, raw: str, size: int) -> tuple[int, int] | str | None:
        """返回 (start,end)；非法/多段返回 None（忽略 Range）；不可满足返回 'unsatisfiable'。"""
        trimmed = raw.strip()
        if not trimmed.lower().startswith("bytes="):
            return None
        spec = trimmed.split("=", 1)[1].strip()
        if spec == "" or "," in spec:
            return None
        match = _RANGE_PATTERN.match(spec)
        if match is None:
            return None
        start_raw, end_raw = match.group("start"), match.group("end")
        if start_raw == "" and end_raw == "":
            return None
        if size <= 0:
            return "unsatisfiable"
        if start_raw == "":
            suffix = int(end_raw)
            if suffix <= 0:
                return "unsatisfiable"
            start = max(0, size - suffix)
            return start, size - 1
        start = int(start_raw)
        if start >= size:
            return "unsatisfiable"
        end = int(end_raw) if end_raw != "" else size - 1
        if end < start:
            return "unsatisfiable"
        end = min(end, size - 1)
        return start, end

    def record_download_start(self, share_id: int, task_id: int, *, size: int = 0) -> int:
        """GET 下载开始时原子递增下载次数并更新最近访问时间；返回最新计数。"""
        conn = self._connect()
        try:
            now = _now()
            conn.execute(
                "UPDATE share_links SET download_count = download_count + 1, last_access_at = ?, "
                "traffic_bytes = traffic_bytes + ? WHERE id = ? AND enabled = 1",
                (now, size, share_id),
            )
            row = conn.execute(
                "SELECT download_count FROM share_links WHERE id = ?", (share_id,)
            ).fetchone()
            return int(row["download_count"] or 0) if row is not None else 0
        finally:
            conn.close()

    def record_traffic(self, share_id: int, bytes_sent: int) -> None:
        if bytes_sent <= 0:
            return
        conn = self._connect()
        try:
            conn.execute("UPDATE share_links SET traffic_bytes = traffic_bytes + ? WHERE id = ?", (bytes_sent, share_id))
        finally:
            conn.close()

    def record_share_hit(self, share_id: int) -> None:
        conn = self._connect()
        try:
            conn.execute("UPDATE share_links SET last_access_at = ? WHERE id = ?", (_now(), share_id))
        finally:
            conn.close()

    def global_download_limit(self) -> int:
        conn = self._connect()
        try:
            value = read_setting(conn, "share.global_download_limit")
        finally:
            conn.close()
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    def refresh_task_share_flag(self, task_id: int) -> None:
        conn = self._connect()
        try:
            now = _now()
            conn.execute(
                "UPDATE tasks SET share_enabled = CASE WHEN EXISTS ("
                "SELECT 1 FROM share_links WHERE task_id = ? AND enabled = 1 "
                "AND (expires_at IS NULL OR expires_at > ?) AND (max_downloads IS NULL OR download_count < max_downloads)"
                ") THEN 1 ELSE 0 END, updated_at = ? WHERE id = ?",
                (task_id, now, now, task_id),
            )
        finally:
            conn.close()


def _quote_filename(name: str) -> str:
    from urllib.parse import quote

    return quote(name, safe="")


def share_token_digest(token: str) -> str:
    """仅用于日志/诊断的短摘要，避免打印明文令牌。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]


def remaining_downloads(row: Mapping[str, Any]) -> int | None:
    if row["max_downloads"] is None:
        return None
    return max(0, int(row["max_downloads"]) - int(row["download_count"] or 0))
