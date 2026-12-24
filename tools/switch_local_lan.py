#!/usr/bin/env python3
"""本机局域网联调一键脚本（Mac 本机 dev 服务 + Switch 局域网直连，docs/06 §6.1）。

流程：start → (status) → switch → （取证）→ restore → stop → status。

设计约束（与仓库 AGENTS.md / docs/06 §6.1 一致）：
- 状态目录在仓库外：默认 ``~/.tsb-local-lan``（``TSB_LAN_HOME`` 可覆盖，0700）。
  ``env`` / ``state.json`` / ``backups/*.orig`` / ``local/remote.conf.local`` 全部 0600；
  日志 0600。**token 明文只写入 0600 本地文件，任何标准输出只显示长度与 sha256 前缀。**
- dev 库独立（``<home>/dev``），不触碰生产库/生产服务；端口默认 8000。
- ``switch`` 前先探测设备控制台 8099，不可达即安全中止、不写设备；写入前备份原
  ``/switch/agent/remote.conf`` 并记录 sha256，写入后等 dev 库设备心跳 ``online``；
  失败/超时自动把备份原样 PUT 回去并回读校验 sha256。
- ``restore`` 回读校验 sha256 与备份一致，并等设备 ``PONG`` 出现 ``tls=on`` + ``hbcode=200``
  （生产心跳被平台接受；v48 热重载免重启）。
- ``stop`` 只终止命令行确为本脚本 dev 服务的 uvicorn 进程，不按端口误杀其他进程。

用法：
  python3 tools/switch_local_lan.py start [--lan-ip 192.168.2.1] [--port 8000] [--device-name 本机联调 Switch]
  python3 tools/switch_local_lan.py status
  python3 tools/switch_local_lan.py switch [--lan-ip 192.168.2.1] [--timeout 90]
  python3 tools/switch_local_lan.py restore [--backup PATH] [--timeout 90]
  python3 tools/switch_local_lan.py stop [--force]

环境变量：TSEED_HOST（设备地址，默认 10.0.99.229）、TSEED_PORT（默认 8099）、
TSB_LAN_HOME（状态目录）、TSB_LAN_DEVICE_NAME。
"""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVICE_DIR = REPO_ROOT / "service"
UVICORN_BIN = SERVICE_DIR / ".venv" / "bin" / "uvicorn"
DEVICE_HOST = os.environ.get("TSEED_HOST", "10.0.99.229")
DEVICE_PORT = int(os.environ.get("TSEED_PORT", "8099"))
DEFAULT_HOME = Path(os.environ.get("TSB_LAN_HOME", "~/.tsb-local-lan")).expanduser()
DEFAULT_PORT = 8000
DEFAULT_DEVICE_NAME = os.environ.get("TSB_LAN_DEVICE_NAME", "本机联调 Switch")
REMOTE_CONF_DEVICE_PATH = "/switch/agent/remote.conf"
CONSOLE_TIMEOUT = 6


class LanError(RuntimeError):
    """带退出码的业务错误（不打印凭据）。"""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


# —— 输出/脱敏 ——


def mask_secret(value: str) -> str:
    """凭据脱敏：只显示长度与 sha256 前缀。"""
    raw = (value or "").encode("utf-8")
    return f"<len={len(raw)} sha256={hashlib.sha256(raw).hexdigest()[:8]}>"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def info(message: str) -> None:
    print(message, flush=True)


# —— 目录/状态/文件（全部 0600 / 0700） ——


def ensure_dir(path: Path, mode: int = 0o700) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, mode)
    except OSError:
        pass
    return path


def write_secret_file(path: Path, text: str) -> None:
    ensure_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def load_kv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def load_state(home: Path) -> dict:
    path = home / "state.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def save_state(home: Path, state: dict) -> None:
    write_secret_file(home / "state.json", json.dumps(state, ensure_ascii=False, indent=2) + "\n")


def parse_remote_conf(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        fields[key.strip()] = value.strip()
    return fields


def compose_local_conf(base_fields: dict[str, str], lan_ip: str, port: int) -> str:
    """基于 dev 设备配置生成联调临时 conf：http 明文、tls off、poll 2s。"""
    fields = dict(base_fields)
    if not fields.get("device_id") or not fields.get("token"):
        raise LanError("dev 设备配置缺少 device_id/token，无法生成联调 conf", 1)
    fields["platform_url"] = f"http://{lan_ip}:{port}"
    fields["poll_interval_s"] = "2"
    fields["tls_verify"] = "off"
    fields.pop("ca_bundle_path", None)
    order = ["platform_url", "device_id", "token", "device_name", "poll_interval_s", "tls_verify"]
    lines = ["# TorrentSeedBox 本机局域网联调临时配置（联调结束由 switch_local_lan.py restore 还原）"]
    for key in order:
        if key in fields:
            lines.append(f"{key}={fields[key]}")
    for key in sorted(fields):
        if key not in order:
            lines.append(f"{key}={fields[key]}")
    return "\n".join(lines) + "\n"


def conf_fingerprint(text: str) -> dict[str, str]:
    """conf 脱敏摘要（不含 token 明文）。"""
    fields = parse_remote_conf(text)
    token = fields.get("token", "")
    return {
        "sha256": sha256_bytes(text.encode("utf-8")),
        "bytes": str(len(text.encode("utf-8"))),
        "platform_url": fields.get("platform_url", ""),
        "device_id": fields.get("device_id", ""),
        "poll_interval_s": fields.get("poll_interval_s", ""),
        "tls_verify": fields.get("tls_verify", ""),
        "token": mask_secret(token) if token else "(none)",
    }


# —— 局域网 IP 探测 ——


def _iface_ip(iface: str) -> str:
    try:
        out = subprocess.check_output(["ifconfig", iface], text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)", out)
    return m.group(1) if m else ""


def detect_lan_ip(device_host: str | None = None) -> str:
    """按设备路由自动探测 Mac 侧局域网 IP（实测 bridge100 → 192.168.2.1）。"""
    host = device_host or DEVICE_HOST
    iface = ""
    try:
        out = subprocess.check_output(["route", "-n", "get", host], text=True, timeout=5)
        m = re.search(r"interface:\s*(\S+)", out)
        if m:
            iface = m.group(1)
    except (OSError, subprocess.SubprocessError):
        iface = ""
    candidates = [iface, "bridge100", "en1", "en0"]
    seen: set[str] = set()
    for name in candidates:
        if not name or name in seen:
            continue
        seen.add(name)
        ip = _iface_ip(name)
        if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
            return ip
    return ""


# —— 设备控制台 8099（自有小客户端，只读 PING/LS/GET + PUT） ——


class ConsoleError(RuntimeError):
    pass


def _console_conn(host: str, port: int, timeout: float) -> socket.socket:
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(timeout)
    return sock


def console_ping(host: str | None = None, port: int | None = None, timeout: float = CONSOLE_TIMEOUT) -> str:
    host = host or DEVICE_HOST
    port = port or DEVICE_PORT
    try:
        sock = _console_conn(host, port, timeout)
    except OSError as exc:
        raise ConsoleError(f"连接 {host}:{port} 失败：{exc}") from exc
    try:
        sock.sendall(b"PING\n")
        data = sock.recv(4096)
    except OSError as exc:
        raise ConsoleError(f"PING 失败：{exc}") from exc
    finally:
        sock.close()
    text = data.decode("utf-8", errors="replace").strip()
    if not text.startswith("PONG"):
        raise ConsoleError(f"非预期 PONG 回包：{text[:80]}")
    return text


def console_get(path: str, host: str | None = None, port: int | None = None, timeout: float = 30.0) -> bytes:
    host = host or DEVICE_HOST
    port = port or DEVICE_PORT
    try:
        sock = _console_conn(host, port, timeout)
    except OSError as exc:
        raise ConsoleError(f"连接 {host}:{port} 失败：{exc}") from exc
    try:
        sock.sendall(("GET %s\n" % path).encode("utf-8"))
        buf = b""
        total: int | None = None
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            if total is None and b"\n" in buf:
                header, rest = buf.split(b"\n", 1)
                if not header.startswith(b"OK"):
                    raise ConsoleError(f"GET {path} 被拒绝：{header[:80].decode(errors='replace')}")
                parts = header.split()
                try:
                    total = int(parts[2])
                except (IndexError, ValueError) as exc:
                    raise ConsoleError(f"GET {path} 头部非法：{header[:80]!r}") from exc
                buf = rest
            if total is not None and len(buf) >= total:
                break
    finally:
        sock.close()
    if total is None or len(buf) < total:
        raise ConsoleError(f"GET {path} 回包不完整（期望 {total}，收到 {len(buf)}）")
    return buf[:total]


def console_put(path: str, data: bytes, host: str | None = None, port: int | None = None, timeout: float = 30.0) -> str:
    host = host or DEVICE_HOST
    port = port or DEVICE_PORT
    try:
        sock = _console_conn(host, port, timeout)
    except OSError as exc:
        raise ConsoleError(f"连接 {host}:{port} 失败：{exc}") from exc
    try:
        sock.sendall(("PUT %s %d\n" % (path, len(data))).encode("utf-8"))
        sent = 0
        while sent < len(data):
            sent += sock.send(data[sent:sent + 16384])
        buf = b""
        while True:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            if b"\n" in buf or b"OK" in buf:
                break
    except OSError as exc:
        raise ConsoleError(f"PUT {path} 失败：{exc}") from exc
    finally:
        sock.close()
    text = buf.decode("utf-8", errors="replace").strip()
    if not text.startswith("OK"):
        raise ConsoleError(f"PUT {path} 被拒绝：{text[:80]}")
    return text


# —— 本机 dev 服务（HTTP API：管理员登录 / 设备 / 健康检查） ——


class LocalApi:
    """对 127.0.0.1:<port> 的最小管理员客户端（cookie 会话）。"""

    def __init__(self, base: str, password: str = "", timeout: float = 15.0) -> None:
        self.base = base.rstrip("/")
        self.password = password
        self.timeout = timeout
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self._logged_in = False

    def call(self, path: str, method: str = "GET", payload: dict | None = None, timeout: float | None = None) -> tuple[int, bytes, float]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        t0 = time.perf_counter()
        try:
            with self.opener.open(req, timeout=timeout or self.timeout) as resp:
                return resp.status, resp.read(), time.perf_counter() - t0
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), time.perf_counter() - t0

    def json_call(self, path: str, method: str = "GET", payload: dict | None = None, timeout: float | None = None) -> tuple[int, dict, float]:
        code, body, dt = self.call(path, method, payload, timeout)
        try:
            parsed = json.loads(body.decode("utf-8")) if body else {}
        except ValueError:
            parsed = {"raw": body[:200].decode("utf-8", errors="replace")}
        return code, parsed, dt

    def login(self) -> None:
        if self._logged_in:
            return
        if not self.password:
            raise LanError("缺少管理员密码（<home>/env 未生成？先执行 start）", 1)
        code, payload, _ = self.json_call("/api/auth/login", "POST", {"password": self.password})
        if code != 200:
            raise LanError(f"dev 服务管理员登录失败（HTTP {code}）", 1)
        self._logged_in = True

    def healthz(self, timeout: float = 3.0) -> dict | None:
        try:
            req = urllib.request.Request(self.base + "/healthz")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                return json.loads(resp.read().decode("utf-8"))
        except (OSError, ValueError, urllib.error.URLError):
            return None

    def device(self, device_id: str) -> dict | None:
        code, payload, _ = self.json_call("/api/devices")
        if code != 200:
            return None
        for item in payload.get("items") or []:
            if str(item.get("device_id")) == device_id:
                return item
        return None

    def device_config_text(self, device_id: str) -> str:
        code, body, _ = self.call(f"/api/devices/{device_id}/config")
        if code != 200:
            raise LanError(f"读取 dev 设备配置失败（HTTP {code}）", 1)
        return body.decode("utf-8")


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _pid_command(pid: int) -> str:
    try:
        return subprocess.check_output(["ps", "-o", "command=", "-p", str(pid)], text=True, timeout=5).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _env_for_service(env_path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """读取/创建 <home>/env（0600）：返回 (kv, 子进程环境)。"""
    kv = load_kv(env_path)
    if not kv.get("TSB_ADMIN_PASSWORD"):
        raise LanError(f"{env_path} 缺少 TSB_ADMIN_PASSWORD", 1)
    env = dict(os.environ)
    for key in ("TSB_DATA_ROOT", "TSB_AUTH_MODE", "TSB_ADMIN_PASSWORD", "TSB_PUBLIC_BASE_URL"):
        if kv.get(key):
            env[key] = kv[key]
    env.pop("ADEP_GATEWAY_SECRET", None)
    env.pop("TSB_GATEWAY_SECRET", None)
    return kv, env


def ensure_env(home: Path, lan_ip: str, port: int) -> dict[str, str]:
    env_path = home / "env"
    kv = load_kv(env_path)
    changed = False
    if not kv.get("TSB_ADMIN_PASSWORD"):
        kv["TSB_ADMIN_PASSWORD"] = secrets.token_urlsafe(24)
        changed = True
    if not kv.get("TSB_DATA_ROOT"):
        kv["TSB_DATA_ROOT"] = str(home / "dev")
        changed = True
    if kv.get("TSB_AUTH_MODE") != "standalone":
        kv["TSB_AUTH_MODE"] = "standalone"
        changed = True
    want_url = f"http://{lan_ip}:{port}" if lan_ip else f"http://127.0.0.1:{port}"
    if kv.get("TSB_PUBLIC_BASE_URL") != want_url:
        kv["TSB_PUBLIC_BASE_URL"] = want_url
        changed = True
    if changed or not env_path.exists():
        lines = [
            "# 本机局域网联调 dev 环境（switch_local_lan.py 生成，0600，勿入库/勿外传）",
            f"TSB_DATA_ROOT={kv['TSB_DATA_ROOT']}",
            f"TSB_AUTH_MODE={kv['TSB_AUTH_MODE']}",
            f"TSB_ADMIN_PASSWORD={kv['TSB_ADMIN_PASSWORD']}",
            f"TSB_PUBLIC_BASE_URL={kv['TSB_PUBLIC_BASE_URL']}",
        ]
        write_secret_file(env_path, "\n".join(lines) + "\n")
    return kv


def _resolve_lan_ip(args_ip: str | None, state: dict, prefer_detect: bool = True) -> str:
    if args_ip:
        return args_ip
    if prefer_detect:
        detected = detect_lan_ip()
        if detected:
            return detected
    return str(state.get("lan_ip") or "")


def cmd_start(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser()
    ensure_dir(home, 0o700)
    state = load_state(home)
    port = int(args.port or state.get("port") or DEFAULT_PORT)
    lan_ip = _resolve_lan_ip(args.lan_ip, state) or "127.0.0.1"
    kv = ensure_env(home, lan_ip, port)
    base = f"http://127.0.0.1:{port}"
    api = LocalApi(base, kv["TSB_ADMIN_PASSWORD"])

    health = api.healthz()
    pid = state.get("pid")
    if health and str(health.get("service")) == "torrentseedbox":
        if not _pid_alive(pid):
            # 服务可能在运行但 state 未记录（例如手工启动），沿用健康检查结果，不重复起进程。
            info(f"[start] dev 服务已在 {port} 端口健康运行（复用，未重复启动）：{health.get('build')}")
        else:
            info(f"[start] dev 服务已运行（pid={pid}，复用）：{health.get('build')}")
    else:
        if _port_in_use(port):
            raise LanError(f"端口 {port} 已被非本脚本 dev 服务占用，先释放或换 --port", 1)
        if not UVICORN_BIN.exists():
            raise LanError(f"未找到 {UVICORN_BIN}（service/.venv 未就绪）", 1)
        log_path = ensure_dir(home / "logs") / "uvicorn.log"
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.close(fd)
        os.chmod(log_path, 0o600)
        _, env = _env_for_service(home / "env")
        with open(log_path, "a", encoding="utf-8") as logf:
            proc = subprocess.Popen(
                [str(UVICORN_BIN), "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", str(port), "--workers", "1"],
                cwd=str(SERVICE_DIR),
                env=env,
                stdout=logf,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        deadline = time.time() + float(args.wait)
        health = None
        while time.time() < deadline:
            if proc.poll() is not None:
                raise LanError(f"dev 服务启动即退出（code={proc.returncode}），查看 {log_path}", 1)
            health = api.healthz(timeout=2.0)
            if health and str(health.get("service")) == "torrentseedbox":
                break
            time.sleep(0.5)
        if not health:
            raise LanError(f"dev 服务 {args.wait}s 内未通过 /healthz，查看 {log_path}", 1)
        state["pid"] = proc.pid
        info(f"[start] dev 服务已启动 pid={proc.pid} port={port} log={log_path}")

    # 管理员登录 → 确保 dev 设备存在 → 生成 0600 本机联调 conf
    api.login()
    device_id = str(state.get("device_id") or "")
    device = api.device(device_id) if device_id else None
    if device is None:
        code, payload, _ = api.json_call("/api/devices", "POST", {"name": args.device_name or DEFAULT_DEVICE_NAME})
        if code != 201:
            raise LanError(f"创建 dev 设备失败（HTTP {code}）：{str(payload)[:160]}", 1)
        device_id = str((payload.get("device") or {}).get("device_id") or "")
        info(f"[start] 已创建设备 {device_id}（name={args.device_name or DEFAULT_DEVICE_NAME}）")
    config_text = api.device_config_text(device_id)
    fields = parse_remote_conf(config_text)
    local_conf = compose_local_conf(fields, lan_ip, port)
    local_path = ensure_dir(home / "local") / "remote.conf.local"
    write_secret_file(local_path, local_conf)

    state.update(
        {
            "home": str(home),
            "port": port,
            "lan_ip": lan_ip,
            "base_url": f"http://{lan_ip}:{port}",
            "device_id": device_id,
            "device_name": fields.get("device_name") or "",
            "data_root": kv.get("TSB_DATA_ROOT", ""),
            "local_conf_path": str(local_path),
            "local_conf_sha256": sha256_bytes(local_conf.encode("utf-8")),
            "updated_at": int(time.time()),
        }
    )
    save_state(home, state)

    info(f"[start] /healthz OK：{json.dumps({k: health.get(k) for k in ('status', 'service', 'version')}, ensure_ascii=False)} build={health.get('build')}")
    info(f"[start] Mac 局域网 IP={lan_ip} 端口={port}（设备侧应访问 {state['base_url']}）")
    info(f"[start] dev 设备 device_id={device_id}（令牌已写入 0600 本地 conf，不回显明文）")
    info(f"[start] 本地联调 conf：{local_path} sha256={state['local_conf_sha256']}")
    info(f"[start] dev 数据目录：{state['data_root']}（仓库外；生产库未触碰）")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser()
    state = load_state(home)
    pid = state.get("pid")
    port = int(state.get("port") or DEFAULT_PORT)
    if not _pid_alive(pid):
        if _port_in_use(port) and args.force:
            info(f"[stop] state 无存活 pid，但端口 {port} 仍被占用；--force 不按端口误杀，请人工确认")
        state.pop("pid", None)
        save_state(home, state)
        info(f"[stop] dev 服务未在运行（幂等返回），端口 {port} {'仍被占用' if _port_in_use(port) else '空闲'}")
        return 0
    cmdline = _pid_command(int(pid))
    if "app.main:create_app" not in cmdline:
        raise LanError(f"pid={pid} 命令行不像 TSB dev 服务，拒绝终止：{cmdline[:120]}", 1)
    try:
        os.kill(int(pid), signal.SIGTERM)
    except ProcessLookupError:
        pass
    # uvicorn 优雅退出会等在途连接（设备长轮询 ?wait=18 可能在途）；等 6s 未退则自动 SIGKILL（先验证过命令行确为本脚本 dev 服务）。
    deadline = time.time() + (6 if not args.force else 3)
    while time.time() < deadline and _pid_alive(int(pid)):
        time.sleep(0.3)
    if _pid_alive(int(pid)):
        info(f"[stop] pid={pid} 优雅退出超时（在途长轮询/连接），升级 SIGKILL")
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
        deadline = time.time() + 5
        while time.time() < deadline and _pid_alive(int(pid)):
            time.sleep(0.2)
    state.pop("pid", None)
    save_state(home, state)
    deadline = time.time() + 8
    while time.time() < deadline and _port_in_use(port):
        time.sleep(0.3)
    in_use = _port_in_use(port)
    if in_use:
        raise LanError(f"已终止 pid={pid}，但端口 {port} 仍被占用", 1)
    info(f"[stop] 已停止 dev 服务 pid={pid}，端口 {port} 已释放")
    return 0


def _compose_local_conf_from_api(home: Path, api: LocalApi, device_id: str, lan_ip: str, port: int) -> tuple[str, Path]:
    config_text = api.device_config_text(device_id)
    fields = parse_remote_conf(config_text)
    local_conf = compose_local_conf(fields, lan_ip, port)
    local_path = ensure_dir(home / "local") / "remote.conf.local"
    write_secret_file(local_path, local_conf)
    return local_conf, local_path


def cmd_switch(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser()
    state = load_state(home)
    device_id = str(state.get("device_id") or "")
    if not device_id:
        raise LanError("尚未 start（state.json 无 device_id）", 1)
    port = int(state.get("port") or DEFAULT_PORT)
    lan_ip = _resolve_lan_ip(args.lan_ip, state)
    if not lan_ip:
        raise LanError("无法确定 Mac 局域网 IP，请用 --lan-ip 指定", 1)
    kv, _ = _env_for_service(home / "env")
    api = LocalApi(f"http://127.0.0.1:{port}", kv["TSB_ADMIN_PASSWORD"])
    health = api.healthz()
    if not health:
        raise LanError(f"dev 服务 {port} 未就绪，先执行 start", 1)
    api.login()

    # 1) 设备可达性预检：不可达直接中止，不写设备
    try:
        pong_before = console_ping()
    except ConsoleError as exc:
        raise LanError(f"设备控制台不可达（{exc}）；未做任何设备写入，remote.conf 保持原状", 2) from exc
    info(f"[switch] 设备在线：{pong_before}")

    # 2) 备份设备当前 remote.conf（0600 仓库外）并记录 sha256
    try:
        orig_bytes = console_get(REMOTE_CONF_DEVICE_PATH)
    except ConsoleError as exc:
        raise LanError(f"读取设备 remote.conf 失败（{exc}）；未做任何写入", 2) from exc
    orig_text = orig_bytes.decode("utf-8", errors="replace")
    orig_sha = sha256_bytes(orig_bytes)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    backup_path = ensure_dir(home / "backups") / f"remote.conf.{stamp}.orig"
    suffix = 1
    while backup_path.exists():
        backup_path = home / "backups" / f"remote.conf.{stamp}-{suffix}.orig"
        suffix += 1
    write_secret_file(backup_path, orig_text)
    orig_fp = conf_fingerprint(orig_text)
    info(f"[switch] 已备份当前配置：{backup_path} sha256={orig_sha}（platform_url={orig_fp['platform_url']} device_id={orig_fp['device_id']} tls={orig_fp['tls_verify']} token={orig_fp['token']}）")

    # 3) 生成并写入本机联调 conf（http/tls off/poll 2s）
    local_conf, local_path = _compose_local_conf_from_api(home, api, device_id, lan_ip, port)
    local_bytes = local_conf.encode("utf-8")
    local_sha = sha256_bytes(local_bytes)
    state["pending_backup"] = {
        "path": str(backup_path),
        "sha256": orig_sha,
        "created_at": int(time.time()),
        "original_platform_url": orig_fp["platform_url"],
        "original_device_id": orig_fp["device_id"],
    }
    state.update({"lan_ip": lan_ip, "base_url": f"http://{lan_ip}:{port}", "local_conf_path": str(local_path), "local_conf_sha256": local_sha})
    save_state(home, state)

    def _rollback() -> None:
        info("[switch] 回滚：把备份配置原样写回设备并校验 sha256 …")
        try:
            console_put(REMOTE_CONF_DEVICE_PATH, orig_bytes)
            for _ in range(3):
                back = console_get(REMOTE_CONF_DEVICE_PATH)
                if sha256_bytes(back) == orig_sha:
                    info(f"[switch] 已回滚并校验通过（sha256={orig_sha}）；pending_backup 保留供核对")
                    return
                time.sleep(1.5)
            info("[switch] 回滚写入后回读 sha256 未立即一致（设备可能抖动）；请稍后执行 restore 复核")
        except ConsoleError as exc:
            info(f"[switch] 回滚写入失败：{exc}；请设备可达后执行 restore（备份 {backup_path}）")

    try:
        reply = console_put(REMOTE_CONF_DEVICE_PATH, local_bytes)
        info(f"[switch] 已写入本机联调配置（{len(local_bytes)} B，sha256={local_sha}；device={device_id} upstream=v48 热重载）reply={reply[:40]}")
    except ConsoleError as exc:
        info(f"[switch] 写入设备失败：{exc}")
        _rollback()
        raise LanError("切换失败：设备写入未完成，已尝试回滚原配置", 2) from exc

    # 4) 回读校验写入生效
    readback_ok = False
    try:
        for _ in range(3):
            back = console_get(REMOTE_CONF_DEVICE_PATH)
            if sha256_bytes(back) == local_sha:
                readback_ok = True
                break
            time.sleep(1.5)
    except ConsoleError:
        readback_ok = False
    if not readback_ok:
        info("[switch] 写入后回读 sha256 未能校验一致")
        _rollback()
        raise LanError("切换失败：回读校验不通过，已回滚原配置", 2)

    # 5) 等 dev 库设备心跳 online（last_seen 晚于切换时刻）
    switched_at = int(time.time())
    deadline = time.time() + float(args.timeout)
    online = False
    last_info = ""
    while time.time() < deadline:
        item = api.device(device_id)
        if item:
            last_seen = int(item.get("last_seen_at") or 0)
            last_info = f"link_state={item.get('link_state')} last_seen_age={switched_at - last_seen if last_seen else '-'}s fw={item.get('firmware')} uptime={item.get('uptime_s')}"
            if item.get("link_state") == "online" and last_seen >= switched_at - 2:
                online = True
                break
        time.sleep(1.0)
    if not online:
        info(f"[switch] 等待本机心跳超时（{args.timeout}s，最后状态：{last_info or '无记录'}）")
        _rollback()
        raise LanError("切换失败：设备未在超时内回连本机 dev 服务，已回滚原配置", 3)

    try:
        pong_after = console_ping()
    except ConsoleError:
        pong_after = "(控制台本轮抖动，未取到 PONG；以 dev 心跳 online 为准)"
    state["switched_at"] = switched_at
    save_state(home, state)
    info(f"[switch] 成功：设备已指向 {state['base_url']}（{last_info}）")
    info(f"[switch] PONG：{pong_after}（未重启设备，v48 热重载生效）")
    info("[switch] 下一步：取证（switch_local_evidence.py）→ 收尾必须 restore → stop → status")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser()
    state = load_state(home)
    backup_path: Path | None = None
    if args.backup:
        backup_path = Path(args.backup).expanduser()
    elif state.get("pending_backup", {}).get("path"):
        backup_path = Path(str(state["pending_backup"]["path"]))
    if backup_path is None or not backup_path.exists():
        backups = sorted((home / "backups").glob("remote.conf.*.orig")) if (home / "backups").exists() else []
        if not backups:
            raise LanError("没有可用备份（先 switch 或 --backup 指定）", 1)
        backup_path = backups[-1]
    orig_bytes = backup_path.read_bytes()
    orig_sha = sha256_bytes(orig_bytes)
    orig_fp = conf_fingerprint(orig_bytes.decode("utf-8", errors="replace"))
    info(f"[restore] 备份：{backup_path} sha256={orig_sha}（platform_url={orig_fp['platform_url']} tls={orig_fp['tls_verify']} token={orig_fp['token']}）")

    try:
        current = console_get(REMOTE_CONF_DEVICE_PATH)
    except ConsoleError as exc:
        raise LanError(f"设备控制台不可达（{exc}）；未写设备，稍后重试 restore", 2) from exc
    cur_sha = sha256_bytes(current)
    if cur_sha == orig_sha:
        info("[restore] 设备当前 remote.conf 已与备份一致（sha256 相同），无需重写")
    else:
        reply = console_put(REMOTE_CONF_DEVICE_PATH, orig_bytes)
        info(f"[restore] 已写回备份配置（{len(orig_bytes)} B）reply={reply[:40]}")
        verified = False
        for _ in range(4):
            try:
                back = console_get(REMOTE_CONF_DEVICE_PATH)
                if sha256_bytes(back) == orig_sha:
                    verified = True
                    break
            except ConsoleError:
                pass
            time.sleep(1.5)
        if not verified:
            raise LanError("还原写入后回读 sha256 不一致，请人工核对设备 /switch/agent/remote.conf", 2)
        info(f"[restore] 回读 sha256 校验一致：{orig_sha}")

    # 等生产心跳被接受：PONG 含 tls=on + hbcode=200
    deadline = time.time() + float(args.timeout)
    last_pong = ""
    ok = False
    while time.time() < deadline:
        try:
            last_pong = console_ping()
        except ConsoleError as exc:
            last_pong = f"(不可达: {exc})"
            time.sleep(2.0)
            continue
        if re.search(r"\btls=on\b", last_pong) and re.search(r"\bhbcode=200\b", last_pong):
            ok = True
            break
        time.sleep(2.0)
    if not ok:
        raise LanError(f"配置已还原，但 {args.timeout}s 内未等到生产心跳确认（最后 PONG：{last_pong[:120]}）；稍后重跑 restore/status 复核", 3)

    state = load_state(home)
    state.pop("pending_backup", None)
    state["restored_at"] = int(time.time())
    state["restore_sha256"] = orig_sha
    save_state(home, state)
    info(f"[restore] 成功：设备已还原（sha256={orig_sha}），PONG：{last_pong}")
    info("[restore] 生产心跳被接受（tls=on hbcode=200）；下一步 stop 停本机 dev 服务")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser()
    state = load_state(home)
    port = int(state.get("port") or DEFAULT_PORT)
    detected_ip = detect_lan_ip()
    lan_ip = detected_ip or str(state.get("lan_ip") or "")
    info(f"[status] Mac 局域网 IP：探测={detected_ip or '(未探测到)'} state={state.get('lan_ip') or '(无)'} 端口={port} 目标 URL={state.get('base_url') or f'http://{lan_ip}:{port}'}")

    service_ok = False
    health = None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
            if resp.status == 200:
                health = json.loads(resp.read().decode("utf-8"))
                service_ok = str(health.get("service")) == "torrentseedbox"
    except Exception:  # noqa: BLE001 - status 纯只读探测，失败如实显示
        health = None
    if service_ok and health:
        build = health.get("build") or {}
        info(f"[status] 本机 dev 服务：OK version={health.get('version')} ref={build.get('ref')} commit={build.get('commit')} pid={state.get('pid') or '(未记录)'}")
    else:
        info(f"[status] 本机 dev 服务：未运行/不健康（端口 {port}）")

    # dev 库设备状态（只读 API）
    device_id = str(state.get("device_id") or "")
    if service_ok and device_id and (home / "env").exists():
        kv = load_kv(home / "env")
        api = LocalApi(f"http://127.0.0.1:{port}", kv.get("TSB_ADMIN_PASSWORD", ""))
        try:
            api.login()
            item = api.device(device_id)
        except Exception:  # noqa: BLE001
            item = None
        if item:
            last_seen = int(item.get("last_seen_at") or 0)
            age = int(time.time()) - last_seen if last_seen else -1
            info(f"[status] dev 库设备 {device_id}：link_state={item.get('link_state')} 心跳age={age}s firmware={item.get('firmware')} uptime={item.get('uptime_s')} switched_at={state.get('switched_at') or '-'}")
        else:
            info(f"[status] dev 库设备 {device_id}：无记录")
    else:
        info(f"[status] dev 库设备：{device_id or '(无 state)'}（服务未运行或无 env，跳过）")

    # 设备控制台 PONG（只读）
    pong = ""
    device_reachable = True
    try:
        pong = console_ping()
        info(f"[status] 设备控制台 PONG：{pong}")
    except ConsoleError as exc:
        device_reachable = False
        info(f"[status] 设备控制台：不可达（{exc}）")

    # 当前设备 remote.conf 指向（只读，token 脱敏）
    point = "unknown"
    cur_fp: dict[str, str] | None = None
    if device_reachable:
        try:
            cur_text = console_get(REMOTE_CONF_DEVICE_PATH).decode("utf-8", errors="replace")
            cur_fp = conf_fingerprint(cur_text)
            url = cur_fp["platform_url"]
            if lan_ip and (f"//{lan_ip}:" in url or "//127.0.0.1:" in url or "//localhost:" in url):
                point = "local"
            elif "box.adep.top" in url:
                point = "production"
            elif url:
                point = "other"
            info(
                "[status] 设备 remote.conf："
                f"platform_url={cur_fp['platform_url']} device_id={cur_fp['device_id']} "
                f"poll_interval_s={cur_fp['poll_interval_s']} tls_verify={cur_fp['tls_verify']} "
                f"token={cur_fp['token']} sha256={cur_fp['sha256']} → 判定：{point}"
            )
            pending = state.get("pending_backup") or {}
            if pending.get("sha256"):
                cmp_txt = "一致" if cur_fp["sha256"] == pending.get("sha256") else "不一致"
                info(f"[status] 与待还原备份（{pending.get('path')}）sha256 对比：{cmp_txt}（备份={pending.get('sha256')}）")
            backups = sorted((home / "backups").glob("remote.conf.*.orig")) if (home / "backups").exists() else []
            if backups:
                b_sha = sha256_bytes(backups[-1].read_bytes())
                info(f"[status] 最新备份 {backups[-1].name} sha256={b_sha} 与本设备当前配置：{'一致' if b_sha == cur_fp['sha256'] else '不一致'}")
            local_sha = str(state.get("local_conf_sha256") or "")
            if local_sha:
                info(f"[status] 本机联调 conf sha256={local_sha} 与设备当前配置：{'一致（指向本机）' if local_sha == cur_fp['sha256'] else '不一致'}")
        except ConsoleError as exc:
            info(f"[status] 读取设备 remote.conf 失败：{exc}")
    else:
        info("[status] 设备不可达，未读取设备 remote.conf（不推算指向）")

    if not device_reachable:
        return 2
    if not service_ok:
        return 0
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="TorrentSeedBox 本机局域网联调一键脚本（dev 服务 + Switch 局域网直连）")
    ap.add_argument("--home", default=str(DEFAULT_HOME), help=f"状态目录（默认 {DEFAULT_HOME}，仓库外，0700）")
    sub = ap.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="启动 dev 服务并准备 dev 设备/本机联调 conf")
    p_start.add_argument("--lan-ip", default="", help="Mac 局域网 IP（默认按设备路由自动探测，如 192.168.2.1）")
    p_start.add_argument("--port", type=int, default=0, help=f"监听端口（默认 {DEFAULT_PORT}）")
    p_start.add_argument("--device-name", default=DEFAULT_DEVICE_NAME, help="新建 dev 设备时的名称")
    p_start.add_argument("--wait", type=float, default=40.0, help="等待 /healthz 就绪秒数")
    p_start.set_defaults(func=cmd_start)

    p_switch = sub.add_parser("switch", help="备份设备 remote.conf 并切到本机 dev 链路（失败自动回滚）")
    p_switch.add_argument("--lan-ip", default="", help="Mac 局域网 IP（默认自动探测）")
    p_switch.add_argument("--timeout", type=float, default=90.0, help="等待设备回连本机心跳秒数")
    p_switch.set_defaults(func=cmd_switch)

    p_status = sub.add_parser("status", help="只读报告本机服务/设备心跳/remote.conf 指向（不输出 token）")
    p_status.set_defaults(func=cmd_status)

    p_restore = sub.add_parser("restore", help="还原设备 remote.conf 并校验 sha256 + 生产心跳")
    p_restore.add_argument("--backup", default="", help="指定备份文件（默认 pending_backup 或最新备份）")
    p_restore.add_argument("--timeout", type=float, default=90.0, help="等待生产心跳 hbcode=200 秒数")
    p_restore.set_defaults(func=cmd_restore)

    p_stop = sub.add_parser("stop", help="停止本机 dev 服务并释放端口")
    p_stop.add_argument("--force", action="store_true", help="SIGTERM 超时后 SIGKILL")
    p_stop.set_defaults(func=cmd_stop)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except LanError as exc:
        info(f"[{args.command}] 错误：{exc}")
        return exc.code
    except KeyboardInterrupt:
        info(f"[{args.command}] 已中断")
        return 130


if __name__ == "__main__":
    sys.exit(main())