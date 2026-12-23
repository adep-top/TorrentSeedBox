"""失败任务自动重试策略：动作白名单/黑名单与失败报文分类（D4 收口）。

背景：旧版 `automation.retry_failed=true` 会把所有历史 failed 任务（只要
`retries < max_retries`、非 note）批量重置为 `dispatched` 重派；其中安装任务因
旧票据失效、nomem 等确定性失败必然再次失败，风险很高。本模块把「是否值得重试」
收敛为显式、可文档化的规则：

- **动作范围**：只读/截图类安全动作默认允许自动重放；状态改变、破坏性动作与
  安装主流程禁止自动重派（手动重试需管理员显式二次确认，见 `devices.retry_task`）。
- **报文分类（fail-closed）**：先命中不可重试黑名单（票据失效/权限/参数/nomem 等
  确定性失败）即不重试；再命中瞬时/环境类白名单（超时/离线/连接类）才允许重试；
  两者都不命中的未知失败默认不重试。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

# 默认允许自动重试的安全动作（只读查询 / 截图 / 建目录；重放无副作用）。
DEFAULT_RETRYABLE_ACTIONS: tuple[str, ...] = (
    "power_info",
    "app_list",
    "fs_list",
    "fs_tree",
    "album_list",
    "screenshot",
    "fs_mkdir",
)

# 禁止自动重派的动作：状态改变 / 破坏性 / 安装主流程。
# 安装（install）多次失败多为票据失效或 nomem，自动重放只会重复失败；
# reboot/shutdown/app_uninstall/fs_delete/fs_move 等重放可能产生破坏或重复执行。
NON_RETRYABLE_ACTIONS: tuple[str, ...] = (
    "install",
    "reboot",
    "shutdown",
    "app_uninstall",
    "app_exit",
    "fs_delete",
    "fs_move",
)

# 手动重试也禁止回放的危险动作（状态改变/破坏性）；install 不在此列——管理员显式二次确认后
# 可重派并重建下载票据。与 `_CONFIRM_ACTIONS` 的危险集合对齐。
DANGER_RETRY_BLOCKED_ACTIONS: tuple[str, ...] = (
    "reboot",
    "shutdown",
    "app_uninstall",
    "app_exit",
    "fs_delete",
    "fs_move",
)

# 不可重试失败报文特征（确定性失败，重放只会再失败或重复副作用）。
_NON_RETRYABLE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"nomem",
        r"out of memory",
        r"内存不足",
        r"rc=-?5\b",
        r"ticket",
        r"票据",
        r"expired",
        r"过期",
        r"permission",
        r"denied",
        r"forbidden",
        r"权限",
        r"invalid",
        r"bad request",
        r"参数错误",
        r"not found",
        r"no such",
        r"不存在",
        r"already",
        r"已安装",
    )
)

# 可重试失败报文特征（瞬时 / 环境类：网络、超时、离线、通道中断、截断传输）。
_RETRYABLE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"timeout",
        r"timed out",
        r"超时",
        r"offline",
        r"离线",
        r"unreachable",
        r"network",
        r"connection",
        r"connect",
        r"reset",
        r"econnreset",
        r"断连",
        # 设备侧本地命令通道未回包 / 下载流截断（瞬时传输故障，重试可从 Range 续传）。
        r"no response",
        r"short \d",
        # 下载流被网关提前截断（HTTP 200/chunked 提前 EOF），安装器读 NSP 失败可断点续传。
        r"nsp read",
        # 设备侧拒绝命令行（含平台侧终态脱敏后误下发 `<redacted>` 的情况）；
        # 安装动作不在自动重试白名单内，仅允许管理员二次确认后手动重试。
        r"^err cmd\b",
        # libcurl 瞬时错误码：7 连不上 / 18 文件截断 / 28 超时 / 35 TLS 握手 /
        # 52 空响应 / 56 接收错误（D27 实测 `http 206 rc=56`）。
        r"rc=7\b",
        r"rc=18\b",
        r"rc=28\b",
        r"rc=35\b",
        r"rc=52\b",
        r"rc=56\b",
        # 网关/源站瞬时状态码：429 限流、502/503/504 网关不可达。
        r"http 429",
        r"http 50[234]",
    )
)


def classify_failure(result_code: int, result_msg: str) -> tuple[bool, str]:
    """按失败报文分类。返回 `(是否可重试, 不可重试原因)`；fail-closed。

    - 命中黑名单 → `(False, "non_retryable_error")`；
    - 未命中黑名单但命中白名单 → `(True, "")`；
    - 其余（空报文 / 未知错误）→ `(False, "unknown_error")`。
    """
    msg = str(result_msg or "")
    if any(pattern.search(msg) for pattern in _NON_RETRYABLE_PATTERNS):
        return False, "non_retryable_error"
    if int(result_code or 0) == 0:
        return False, "not_failed"
    if any(pattern.search(msg) for pattern in _RETRYABLE_PATTERNS):
        return True, ""
    return False, "unknown_error"


def action_retryable(action: str) -> bool:
    """该动作是否在自动重试动作白名单内（危险动作不在内）。"""
    return action not in NON_RETRYABLE_ACTIONS


def validate_retry_actions(actions: list[str]) -> list[str]:
    """校验动作白名单：未知动作 / 禁止自动重试的动作均拒绝。返回去重后的列表。"""
    from .devices import _ACTIONS  # 避免与 devices.py 形成模块级循环导入

    allowed = set(_ACTIONS)
    cleaned: list[str] = []
    for raw in actions:
        action = str(raw or "").strip()
        if not action:
            continue
        if action not in allowed:
            raise ValueError(f"未知动作：{action}")
        if action in NON_RETRYABLE_ACTIONS:
            raise ValueError(f"动作 {action} 禁止自动重试（危险/安装主流程）")
        if action not in cleaned:
            cleaned.append(action)
    return cleaned


def retry_scope_summary(cfg: Mapping[str, Any]) -> str:
    """生成审计/日志用的范围摘要（不含敏感信息）。"""
    devices = cfg.get("retry_devices") or []
    actions = cfg.get("retry_actions") or list(DEFAULT_RETRYABLE_ACTIONS)
    window = int(cfg.get("retry_window_sec") or 0)
    concurrent = int(cfg.get("retry_max_concurrent") or 2)
    window_text = f"最近 {window}s" if window > 0 else "仅开启策略后新失败的任务"
    return (
        f"范围：设备={','.join(devices) or '全部'}；动作={','.join(actions)}；"
        f"时间窗={window_text}；并发上限={concurrent}；次数上限={cfg.get('max_retries', 1)}"
    )
