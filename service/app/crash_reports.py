"""设备崩溃感知与上报（E3 / docs/17 §E3）。

解析 Switch 崩溃报告 / sys 日志尾部，提取错误码、Program ID、摘要；脱敏、限长、去重后
写入 ``device_events`` 并复用既有通知渠道。解析失败或不可识别时只落一条低级别事件，
不抛异常，不阻塞心跳主循环。

设备端当前（v43/v44）尚未主动上报崩溃；平台侧两条最小可靠接入：
  1. 心跳 payload 可选 ``crash`` 对象/字符串（设备在重启前/异常退出时附带上一次现场）；
  2. 预留设备自上报端点 ``POST /api/devices/me/crash``，供后续 sysmodule 接入。
平台也可在设备在线时通过既有命令通道拉取 sys 日志尾部（只读、限长、脱敏）。
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

_logger = logging.getLogger("tsb.crash")

# 单份崩溃报告进入平台的上限（尾部截取）；摘要与详情另有限长。
_MAX_REPORT_BYTES = 16 * 1024
_MAX_SUMMARY_CHARS = 2000
_MAX_DETAIL_CHARS = 6000

_SWITCH_ERROR_CODE_RE = re.compile(r"\b(\d{4}-\d{4})\b")
_HEX_RESULT_RE = re.compile(r"\b0x([0-9a-fA-F]{1,8})\b")
_PROGRAM_ID_RE = re.compile(r"\b([0-9a-fA-F]{16})\b")
_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_SECRET_RE = re.compile(
    r"(?i)(token|secret|authorization|bearer|x-device-token)\s*[:=]\s*[^\s\"']+"
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

# 已知致命结果码：2168-0002 = 0x4a8（栈/内存异常）。
_FATAL_ERROR_PREFIXES = ("2168-",)
_FATAL_HEX_CODES = {"4a8"}
_SUMMARY_LINE_RE = re.compile(
    r"(?i)(abort|fatal|hang|crash|error code|program id|title id|result|PC:|LR:|SP:|reboot|restart|panic)"
)


def tail_text(text: str, max_bytes: int = _MAX_REPORT_BYTES) -> str:
    """只保留尾部 max_bytes，避免整份报告灌进平台；按 UTF-8 字符边界截断。"""
    if not text:
        return ""
    data = text.encode("utf-8", errors="replace")
    if len(data) <= max_bytes:
        return text
    tail = data[-max_bytes:]
    # 去掉开头被截断的多字节字符续字节，避免解码出替换字符。
    while tail and (tail[0] & 0xC0) == 0x80:
        tail = tail[1:]
    return tail.decode("utf-8", errors="replace")


def redact(text: str) -> str:
    """脱敏：URL、密钥/Token、内网 IPv4 不落库落事件。"""
    if not text:
        return ""
    text = _URL_RE.sub("<redacted-url>", text)
    text = _SECRET_RE.sub(r"\1=<redacted-secret>", text)
    text = _IPV4_RE.sub("<redacted-ip>", text)
    return text


def _pick_program_id(lines: list[str]) -> str:
    for line in lines:
        m = _PROGRAM_ID_RE.search(line)
        if m:
            return m.group(1).lower()
    return ""


def parse_crash(text: str) -> dict[str, Any]:
    """从报告/日志文本中提取崩溃信号。

    返回字段：recognized、error_code、hex_code、program_id、summary、severity。
    解析保持宽容：提取不到明确崩溃信号时 recognized=False，不判为崩溃。
    """
    cleaned = redact(tail_text(text))
    lines = [ln.rstrip() for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        return {"recognized": False, "error_code": "", "hex_code": "",
                "program_id": "", "summary": "", "severity": "warning"}

    error_code = ""
    for line in lines:
        m = _SWITCH_ERROR_CODE_RE.search(line)
        if m:
            error_code = m.group(1)
            break

    hex_code = ""
    for line in lines:
        if re.search(r"(?i)(abort|result|error|rc|code|fatal)", line):
            m = _HEX_RESULT_RE.search(line)
            if m and m.group(1).lower() != "0":
                hex_code = "0x" + m.group(1).lower()
                break
    if not hex_code:
        for line in lines:
            m = _HEX_RESULT_RE.search(line)
            if m and m.group(1).lower() != "0":
                hex_code = "0x" + m.group(1).lower()
                break

    program_id = _pick_program_id(lines)

    summary_lines = [ln for ln in lines if _SUMMARY_LINE_RE.search(ln)]
    if not summary_lines:
        summary_lines = lines[-3:]
    summary = "\n".join(summary_lines)[-_MAX_SUMMARY_CHARS:]

    fatal = any(error_code.startswith(p) for p in _FATAL_ERROR_PREFIXES) or (
        hex_code and hex_code[2:] in _FATAL_HEX_CODES
    )
    recognized = bool(error_code or fatal or (program_id and summary_lines and
                                              _SUMMARY_LINE_RE.search(cleaned)))
    severity = "critical" if fatal else "warning"
    return {
        "recognized": recognized,
        "error_code": error_code,
        "hex_code": hex_code,
        "program_id": program_id,
        "summary": summary,
        "severity": severity,
    }


def _summary_hash(parsed: dict[str, Any]) -> str:
    basis = "|".join(
        [parsed.get("error_code", ""), parsed.get("hex_code", ""), parsed.get("program_id", ""),
         parsed.get("summary", "")]
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:12]


class CrashReportService:
    """崩溃报告入库 + 通知；失败隔离，不向主流程抛异常。"""

    def __init__(self, notifier: Any | None = None) -> None:
        self.notifier = notifier

    def ingest(
        self,
        device_id: str,
        text: str,
        *,
        source: str = "crash_report",
        firmware: str | None = None,
    ) -> dict[str, Any]:
        """解析并上报一条崩溃现场。返回处理结果 dict（含 recognized 与 event 记录）。"""
        if not text or not text.strip():
            return {"recognized": False, "reason": "empty", "event": None}
        try:
            parsed = parse_crash(text)
        except Exception as exc:  # 解析异常隔离：落一条 info 事件，不抛
            _logger.warning("崩溃报告解析失败（已脱敏）：%s", type(exc).__name__)
            event = None
            if self.notifier is not None:
                event = self.notifier.notify(
                    device_id=device_id,
                    event_type="device_crash_parse_failed",
                    level="info",
                    message="崩溃报告解析失败",
                    detail={"source": source, "firmware": firmware,
                            "reason": type(exc).__name__},
                    dedup_key=f"device_crash_parse:{device_id}:{type(exc).__name__}",
                )
            return {"recognized": False, "reason": "parse_failed", "event": event}

        if not parsed["recognized"]:
            return {"recognized": False, "reason": "no_signal", "event": None}

        detail: dict[str, Any] = {
            "source": source,
            "firmware": firmware,
            "error_code": parsed["error_code"],
            "hex_code": parsed["hex_code"],
            "program_id": parsed["program_id"],
            "summary": parsed["summary"][-_MAX_DETAIL_CHARS:],
        }
        label = " ".join(x for x in (parsed["program_id"], parsed["error_code"],
                                     parsed["hex_code"]) if x).strip()
        message = f"设备崩溃 {label}".strip()
        dedup_key = f"device_crash:{device_id}:{parsed['error_code'] or '-'}:" \
                    f"{parsed['program_id'] or '-'}:{_summary_hash(parsed)}"
        event = None
        if self.notifier is not None:
            event = self.notifier.notify(
                device_id=device_id,
                event_type="device_crash",
                level=parsed["severity"],
                message=message,
                detail=detail,
                dedup_key=dedup_key,
                # D41：窗口内重复崩溃不再向 device_events 落 deduped 行，防心跳刷屏。
                persist_deduped=False,
            )
        return {"recognized": True, "event": event, "detail": detail}
