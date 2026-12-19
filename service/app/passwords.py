"""PBKDF2-HMAC-SHA256 密码哈希（独立部署管理员密码与分享访问密码共用）。

格式：`pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>`。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

PASSWORD_ITERATIONS = 120_000
_MAX_ITERATIONS = 5_000_000


def hash_password(password: str, *, iterations: int = PASSWORD_ITERATIONS) -> str:
    """加盐哈希，格式 `pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>`。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """校验明文密码是否匹配 `hash_password` 产出的编码串；格式非法返回 False。"""
    if not isinstance(password, str) or not isinstance(encoded, str):
        return False
    try:
        algorithm, iterations_raw, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iterations_raw)
        if iterations <= 0 or iterations > _MAX_ITERATIONS:
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected)


def is_password_hash(value: str) -> bool:
    """粗略校验编码串格式（不校验密码），用于启动配置检查。"""
    if not isinstance(value, str):
        return False
    parts = value.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        if iterations <= 0 or iterations > _MAX_ITERATIONS:
            return False
        bytes.fromhex(parts[2])
        bytes.fromhex(parts[3])
    except (ValueError, TypeError):
        return False
    return bool(parts[2]) and bool(parts[3])