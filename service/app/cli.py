"""命令行辅助工具：`python -m app.cli <command>`。

- `hash-password`：生成管理员密码哈希（供 `TSB_ADMIN_PASSWORD_HASH` / `[auth].admin_password_hash` 使用）。
- `check-config`：加载当前环境配置并打印鉴权模式、数据根与公开地址（不打印任何密钥）。
"""

from __future__ import annotations

import argparse
import getpass
import sys

from .config import ConfigError, load_settings
from .passwords import hash_password


def _command_hash_password(args: argparse.Namespace) -> int:
    password = args.password
    if password is None:
        password = getpass.getpass("管理员密码：")
        confirm = getpass.getpass("再次输入：")
        if password != confirm:
            print("两次输入不一致", file=sys.stderr)
            return 2
    if not password:
        print("密码不能为空", file=sys.stderr)
        return 2
    print(hash_password(password))
    return 0


def _command_check_config(_args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 1
    print(f"auth_mode={settings.auth_mode}")
    print(f"data_root={settings.data_root}")
    print(f"public_base_url={settings.public_base_url}")
    print(f"session_ttl_sec={settings.session_ttl_sec}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="TorrentSeedBox CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    hash_parser = subparsers.add_parser("hash-password", help="生成管理员密码哈希")
    hash_parser.add_argument("password", nargs="?", help="可选；省略时交互输入")
    hash_parser.set_defaults(func=_command_hash_password)

    check_parser = subparsers.add_parser("check-config", help="检查当前配置")
    check_parser.set_defaults(func=_command_check_config)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())