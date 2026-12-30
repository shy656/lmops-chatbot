"""鉴权服务：密码哈希 + JWT 签发/验证 + 注册/登录/账号管理。"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from injector import inject
from werkzeug.security import check_password_hash, generate_password_hash

from config.settings import Settings
from internal.service import storage

# 用户名规则：3~32 位，仅支持中文、字母、数字、下划线和连字符
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fa5]{3,32}$")
VALID_ROLES = ("admin", "user")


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

    # ---------- 输入校验 ----------
    @staticmethod
    def validate_username(username: str) -> str:
        username = (username or "").strip()
        if not username:
            raise ValueError("用户名不能为空")
        if not USERNAME_PATTERN.match(username):
            raise ValueError("用户名需为 3~32 位，仅支持中文、字母、数字、下划线和连字符")
        return username

    @staticmethod
    def validate_password(password: str) -> str:
        if not isinstance(password, str) or len(password) < 10:
            raise ValueError("密码至少 10 位")
        if not re.search(r"[a-zA-Z]", password):
            raise ValueError("密码必须包含至少一个字母")
        if not re.search(r"\d", password):
            raise ValueError("密码必须包含至少一个数字")
        return password

    # ---------- JWT ----------
    def encode_token(self, user_id: int, token_version: int = 0) -> str:
        """签发 token（含 user_id + token_version + 过期时间）。"""
        payload = {
            "user_id": user_id,
            "tv": int(token_version or 0),
            "exp": datetime.now(timezone.utc) + timedelta(hours=self.settings.token_expire_hours),
        }
        return jwt.encode(payload, self.settings.secret_key, algorithm="HS256")

    def issue_token(self, user_id: int) -> str:
        """按数据库中该用户当前的 token_version 签发 token。"""
        user = storage.get_user_by_id(user_id)
        if not user:
            raise ValueError("用户不存在")
        return self.encode_token(user_id, user.get("token_version") or 0)

    def decode_token(self, token: str) -> dict:
        """验证并解析 token，失败抛异常。"""
        return jwt.decode(token, self.settings.secret_key, algorithms=["HS256"])

    # ---------- 注册 / 登录 ----------
    def register(self, username: str, password: str) -> int:
        username = self.validate_username(username)
        self.validate_password(password)
        if storage.get_user_by_username(username):
            raise ValueError("用户名已存在")
        # 第一个注册的用户自动成为管理员
        role = "admin" if storage.count_users() == 0 else "user"
        user_id = storage.create_user(username, self.hash_password(password), role)
        if user_id is None:
            raise ValueError("用户名已存在")
        return user_id

    def create_user(self, username: str, password: str, role: str = "user") -> int:
        """管理员后台直接创建账号（可指定角色）。"""
        username = self.validate_username(username)
        self.validate_password(password)
        if role not in VALID_ROLES:
            raise ValueError("role 只能是 admin 或 user")
        if storage.get_user_by_username(username):
            raise ValueError("用户名已存在")
        user_id = storage.create_user(username, self.hash_password(password), role)
        if user_id is None:
            raise ValueError("用户名已存在")
        return user_id

    def login(self, username: str, password: str) -> str:
        user = storage.get_user_by_username(username)
        if not user or not self.verify_password(password, user["password_hash"]):
            raise ValueError("用户名或密码错误")
        if not user.get("is_active", 1):
            raise ValueError("账号已被禁用，请联系管理员")
        return self.encode_token(user["id"], user.get("token_version") or 0)

    # ---------- 密码管理 ----------
    def change_password(self, user_id: int, old_password: str, new_password: str) -> str:
        """用户自助修改密码：先验证原密码，再写入新密码哈希。

        token_version 会 +1，使已签发的旧 token 全部失效；返回给当前会话一个新 token。
        """
        user = storage.get_user_by_id(user_id)
        if not user:
            raise ValueError("用户不存在")
        if not self.verify_password(old_password or "", user["password_hash"]):
            raise ValueError("原密码错误")
        self.validate_password(new_password)
        storage.update_user_password(user_id, self.hash_password(new_password))
        return self.issue_token(user_id)

    def reset_password(self, user_id: int, new_password: str) -> None:
        """管理员重置指定用户密码。"""
        self.validate_password(new_password)
        if not storage.update_user_password(user_id, self.hash_password(new_password)):
            raise ValueError("用户不存在")
