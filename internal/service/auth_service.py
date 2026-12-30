"""鉴权服务：密码哈希 + JWT 签发/验证 + 注册/登录。"""

import jwt
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from injector import inject
from werkzeug.security import check_password_hash, generate_password_hash

from config.settings import Settings
from internal.service import storage


@inject
@dataclass
class AuthService:
    """鉴权业务逻辑层。"""

    settings: Settings

    # ---------- 密码哈希 ----------
    @staticmethod
    def hash_password(raw: str) -> str:
        """明文密码 → 哈希（存数据库的是这个）。"""
        return generate_password_hash(raw)

    @staticmethod
    def verify_password(raw: str, hashed: str) -> bool:
        """验证明文密码是否匹配哈希。"""
        return check_password_hash(hashed, raw)

    # ---------- JWT ----------
    def encode_token(self, user_id: int) -> str:
        """签发 token（含 user_id + 过期时间）。"""
        payload = {
            "user_id": user_id,
            "exp": datetime.now(timezone.utc) + timedelta(hours=self.settings.token_expire_hours),
        }
        return jwt.encode(payload, self.settings.secret_key, algorithm="HS256")

    def decode_token(self, token: str) -> dict:
        """验证并解析 token，失败抛异常。"""
        return jwt.decode(token, self.settings.secret_key, algorithms=["HS256"])

    # ---------- 注册 / 登录 ----------
    def register(self, username: str, password: str) -> int:
        username = username.strip()
        if not username:
            raise ValueError("用户名不能为空")
        if storage.get_user_by_username(username):
            raise ValueError("用户名已存在")
        if len(password) < 10:
            raise ValueError("密码至少 10 位")
        if not re.search(r"[a-zA-Z]", password):
            raise ValueError("密码必须包含至少一个字母")
        if not re.search(r"\d", password):
            raise ValueError("密码必须包含至少一个数字")
        # 第一个注册的用户自动成为管理员
        role = "admin" if storage.count_users() == 0 else "user"
        user_id = storage.create_user(username, self.hash_password(password), role)
        if user_id is None:
            raise ValueError("用户名已存在")
        return user_id

    def login(self, username: str, password: str) -> str:
        user = storage.get_user_by_username(username)
        if not user or not self.verify_password(password, user["password_hash"]):
            raise ValueError("用户名或密码错误")
        return self.encode_token(user["id"])
