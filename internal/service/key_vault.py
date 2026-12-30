"""用户 API Key 的加解密与脱敏。

加密密钥来源优先级：
1. 环境变量 API_KEY_ENCRYPTION_KEY（建议生产单独配置，改了之后旧密文无法解密）
2. 回退用 SECRET_KEY 派生（本地开发少配一个变量也能跑）
"""

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken

_DEFAULT_SECRET = "dev-secret-key-change-me-0123456789abcdefghijklmnopqrstuvwxyz"


def _fernet() -> Fernet:
    raw = os.getenv("API_KEY_ENCRYPTION_KEY") or os.getenv("SECRET_KEY") or _DEFAULT_SECRET
    key = base64.urlsafe_b64encode(hashlib.sha256(raw.encode("utf-8")).digest())
    return Fernet(key)


def validate_api_key(raw: str) -> str:
    """校验并清洗用户输入的 API Key；不合法抛 ValueError（错误信息可直接给用户看）。"""
    if not isinstance(raw, str):
        raise ValueError("API Key 必须是字符串")
    key = raw.strip()
    if len(key) < 20 or len(key) > 256 or any(ch.isspace() for ch in key):
        raise ValueError("API Key 格式不正确，请检查是否复制完整")
    return key


def mask_api_key(key: str) -> str:
    """只保留首 3 位和末 4 位用于展示，例如 sk-****abcd。"""
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return f"{key[:3]}****{key[-4:]}"


def encrypt_api_key(key: str) -> str:
    return _fernet().encrypt(key.encode("utf-8")).decode("ascii")


def decrypt_api_key(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as e:
        raise ValueError("已保存的 API Key 无法解密，请重新填写") from e
