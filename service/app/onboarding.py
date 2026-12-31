"""I3 多设备接入向导：conf 模板、SD 写入步骤与连通性自检口径（docs/17 §I I3）。

设计约束：
- 模板/响应只使用显式占位符（`<DEVICE_TOKEN>` 等），**绝不**输出真实 token、token 哈希或任何密钥；
- 本模块为纯函数：只读 devices 行派生自检状态，不写库、不触达设备、不下发命令；
- 字段名以 sysmodule 实际解析为准（`device-agent/sysmodule/source/main.c` `confParseText`）：
  `platform_url / token / device_id / poll_interval_s / tls_verify / ca_bundle_path`。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# 心跳阈值与默认轮询间隔口径与 devices.py 保持一致（见 docs/15 §13.2）
DEVICE_ONLINE_TTL_SEC = 45
DEVICE_POLL_INTERVAL_SEC = 15

# 显式占位符：出现在模板/响应中，便于单测与审计扫描识别「这里不是真实凭据」
PLACEHOLDER_TOKEN = "<DEVICE_TOKEN>"
PLACEHOLDER_PLATFORM_URL = "<PLATFORM_URL>"
PLACEHOLDER_DEVICE_ID = "<DEVICE_ID>"
PLACEHOLDER_POLL_INTERVAL = "<POLL_INTERVAL_S>"

# 设备端实际解析的配置字段（与 sysmodule confParseText 对齐）
CONF_FIELDS: list[dict[str, str]] = [
    {
        "key": "platform_url",
        "label": "平台访问地址",
        "description": "平台对外可访问的 https 地址；设备通过该地址出站心跳与拉取任务。",
        "placeholder": PLACEHOLDER_PLATFORM_URL,
    },
    {
        "key": "device_id",
        "label": "设备 ID",
        "description": "平台预配生成的设备标识，与 token 一一对应；可在设备列表复制。",
        "placeholder": PLACEHOLDER_DEVICE_ID,
    },
    {
        "key": "token",
        "label": "设备 Token（机密）",
        "description": "设备鉴权凭据；向导模板只放占位符，真实 token 在创建/重置设备后由管理员一次性查看，"
        "不入库到模板、不在响应/日志/审计中回显。",
        "placeholder": PLACEHOLDER_TOKEN,
    },
    {
        "key": "poll_interval_s",
        "label": "心跳间隔（秒）",
        "description": "设备出站心跳周期，取值 5–300，默认 15。",
        "placeholder": PLACEHOLDER_POLL_INTERVAL,
    },
    {
        "key": "tls_verify",
        "label": "TLS 证书校验",
        "description": "'on' 校验平台证书链；'off' 关闭校验（不推荐）；未填按自动处理。",
        "placeholder": "on",
    },
    {
        "key": "ca_bundle_path",
        "label": "CA 证书路径（可选）",
        "description": "自签/私有 CA 场景下放置 CA 包的 SD 卡路径；使用平台公开 CA 时可保留默认值。",
        "placeholder": "/switch/agent/ca-bundle.crt",
    },
]

# SD 卡写入步骤（结构化数据，前端按序渲染，不把步骤文案写死在前端）
SD_WRITE_STEPS: list[dict[str, str]] = [
    {
        "title": "取出 SD 卡并接入电脑",
        "detail": "关机后取出 Switch SD 卡，通过读卡器接入电脑；在卡根目录（能看到 Nintendo 文件夹的一层）找到或新建 switch/agent/ 目录。",
    },
    {
        "title": "写入 remote.conf",
        "detail": "把配置模板内容保存为 switch/agent/remote.conf：UTF-8 编码、无 BOM；每行 key=value，# 开头为注释；按说明替换占位符，其余字段保持不变。",
    },
    {
        "title": "部署包文件就位",
        "detail": "部署包 ZIP 内已是 SD 卡最终目录结构：sysmodule 放在 atmosphere/contents/<sys-id>/exefs.nsp，bridge 放在 switch/tseed-bridge.nro，并含空文件 flags/boot2.flag 与 switch/agent/awake.flag；解压后把 atmosphere、switch 两个文件夹整体合并到卡根目录，同名目录选「合并」。",
    },
    {
        "title": "核对后插回 Switch",
        "detail": "确认 remote.conf 字段齐全、占位符已按说明替换；安全弹出 SD 卡，插回 Switch 后重启。",
    },
    {
        "title": "回到向导等待上线",
        "detail": "在本页「连通性自检」查看心跳状态；约一个心跳周期（默认 15 秒）后设备应从「等待心跳」变为「已连通」。",
    },
]

SD_FILES: list[dict[str, str]] = [
    {
        "path": "switch/agent/remote.conf",
        "encoding": "UTF-8（无 BOM）",
        "description": "接入配置；向导提供的是占位模板，真实 token 不写进模板。",
        "verify": "字段齐全、占位符已按说明替换、无多余引号或空格。",
    },
    {
        "path": "switch/agent/awake.flag",
        "encoding": "空文件",
        "description": "常驻唤醒标记，由部署包一并放置，无需手动新建。",
        "verify": "文件存在且大小为 0。",
    },
    {
        "path": "atmosphere/contents/<sys-id>/flags/boot2.flag",
        "encoding": "空文件",
        "description": "sysmodule 开机自启标记，由部署包一并放置。",
        "verify": "文件存在且大小为 0。",
    },
]

# 自检失败时的常见错误码与排查建议（平台侧观测不到具体码，作为 advisory 清单返回）
TROUBLESHOOTING: list[dict[str, str]] = [
    {
        "code": "400",
        "title": "配置 / 参数错误",
        "advice": "症状：sysmodule 启动后始终未出站心跳。排查：remote.conf 字段名或取值错误、poll_interval_s 超出 5–300、tls_verify 取值非法；对照模板逐行核对，删除多余引号与空格。",
    },
    {
        "code": "401",
        "title": "Token 无效或未生效",
        "advice": "症状：平台拒绝心跳，token 与 device_id 不对应。排查：Token 已被重置或这台设备套用了另一台的配置；在设备详情核对 token 提示串，必要时重置 Token 后重新生成配置并重新写入 SD 卡。",
    },
    {
        "code": "404",
        "title": "设备未注册",
        "advice": "症状：平台查无该 device_id。排查：设备已被删除、或配置来自另一套平台；回到设备列表确认这台设备存在，再重新预配。",
    },
    {
        "code": "timeout",
        "title": "网络不可达 / TLS 校验失败",
        "advice": "症状：心跳超时，Switch 无法访问平台域名。排查：Switch 联网与 DNS、平台域名可达性；tls_verify=on 时核对证书链与 ca_bundle_path 指向的 CA 包；自签证书场景需把对应 CA 放到 SD 卡指定路径。",
    },
]

TOKEN_NOTE = (
    "设备 Token 是机密凭据：在「添加 Switch 设备」创建成功后由平台一次性展示；管理员也可在设备行"
    "复制/下载既有配置。向导模板、响应、日志与审计均不回显真实 token 或 token 哈希。"
)


def render_conf_template(
    *,
    platform_url: str,
    device_id: str,
    poll_interval: int | str = DEVICE_POLL_INTERVAL_SEC,
    token_placeholder: str = PLACEHOLDER_TOKEN,
) -> str:
    """渲染占位符 conf 文本；token 恒为占位符，不接收也不输出真实凭据。"""
    lines = [
        "# TorrentSeedBox Switch 远程接入配置（向导模板，占位符不含真实凭据）",
        "# 复制到 SD 卡 switch/agent/remote.conf；仅替换 <...> 占位项，其余字段保持不变。",
        f"platform_url={platform_url}",
        f"device_id={device_id}",
        f"token={token_placeholder}",
        f"poll_interval_s={poll_interval}",
        "tls_verify=on",
        "ca_bundle_path=/switch/agent/ca-bundle.crt",
    ]
    return "\n".join(lines) + "\n"


def wizard_template(*, platform_url: str) -> dict[str, Any]:
    """通用向导载荷（设备无关、不含机密）：字段说明、SD 步骤、错误码排查、Token 获取说明。"""
    return {
        "conf_template": render_conf_template(
            platform_url=platform_url,
            device_id=PLACEHOLDER_DEVICE_ID,
            poll_interval=PLACEHOLDER_POLL_INTERVAL,
        ),
        "fields": CONF_FIELDS,
        "sd_steps": SD_WRITE_STEPS,
        "sd_files": SD_FILES,
        "troubleshooting": TROUBLESHOOTING,
        "token_note": TOKEN_NOTE,
    }


def _humanize_age(age_sec: int) -> str:
    """把心跳超时秒数转成易读文案（只用于提示，不改变阈值判断）。"""
    age = max(0, int(age_sec))
    if age < 90:
        return f"{age} 秒"
    if age < 3600:
        return f"{age // 60} 分钟"
    if age < 86400:
        hours, minutes = age // 3600, (age % 3600) // 60
        return f"{hours} 小时 {minutes} 分钟" if minutes else f"{hours} 小时"
    days, rem = age // 86400, age % 86400
    hours = rem // 3600
    return f"{days} 天 {hours} 小时" if hours else f"{days} 天"


def self_check(row: Mapping[str, Any], *, now: int) -> dict[str, Any]:
    """基于 devices 真实心跳字段派生自检状态；不触达设备、不伪造成功。

    state:
    - `waiting`：从未上报心跳（last_seen_at 为空）；
    - `connected`：最近心跳在 TTL 内；
    - `failed`：曾上报心跳但已超时离线。
    """
    last_seen = row["last_seen_at"]
    machine_state = str(row["machine_state"] or "unknown")
    if last_seen is None or int(last_seen) == 0:
        state = "waiting"
        age_sec: int | None = None
        reasons = ["尚未收到设备心跳：等待 Switch 携带 remote.conf 出站上线。"]
    else:
        age_sec = max(0, now - int(last_seen))
        if age_sec <= DEVICE_ONLINE_TTL_SEC:
            state = "connected"
            reasons = ["最近心跳正常，设备已连通。"]
        else:
            state = "failed"
            reasons = [
                f"心跳已超时：最后心跳约 {_humanize_age(age_sec)}前，超过 {DEVICE_ONLINE_TTL_SEC} 秒阈值。"
            ]
    return {
        "state": state,
        "last_seen_at": int(last_seen) if last_seen is not None else None,
        "age_sec": age_sec,
        "timeout_sec": DEVICE_ONLINE_TTL_SEC,
        "firmware": str(row["firmware"] or ""),
        "machine_state": machine_state,
        "status": str(row["status"] or ""),
        "reasons": reasons,
        "troubleshooting": TROUBLESHOOTING,
    }
