"""鉴权控制器：注册、登录、当前用户。"""

from dataclasses import dataclass

from flask import jsonify, request
from injector import inject

from config.settings import Settings
from internal.service import storage
from internal.service.auth_service import AuthService
from internal.service.config_service import register_allowed, runtime_limit
from internal.service.rate_limit import client_ip, limiter


@inject
@dataclass
class AuthHandler:
    """鉴权控制器。"""

    auth_service: AuthService
    settings: Settings

    def config(self):
        """公开的鉴权配置（登录页用它决定是否显示注册入口）。"""
        return jsonify({"allow_register": register_allowed(self.settings)})

    def register(self):
        if not register_allowed(self.settings):
            return jsonify({"error": "当前已关闭注册，请使用管理员提供的账号登录"}), 403
        allowed, retry = limiter.hit(
            f"register:{client_ip()}", runtime_limit("register_limit_per_hour"), 3600
        )
        if not allowed:
            return self._rate_limited(retry, "注册")
        data = request.get_json(force=True, silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"error": "请求体必须是 JSON 对象"}), 400
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        try:
            user_id = self.auth_service.register(username, password)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"id": user_id, "username": username}), 201

    def login(self):
        data = request.get_json(force=True, silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"error": "请求体必须是 JSON 对象"}), 400
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        # 按 IP + 用户名限流，防止暴力猜密码（也避免锁定其他 IP 上的同名用户）
        allowed, retry = limiter.hit(
            f"login:{client_ip()}:{username.lower()}", runtime_limit("login_limit_per_15min"), 900
        )
        if not allowed:
            return self._rate_limited(retry, "登录尝试")
        try:
            token = self.auth_service.login(username, password)
        except ValueError as e:
            return jsonify({"error": str(e)}), 401
        user = storage.get_user_by_username(username)
        return jsonify({"token": token, "username": username, "role": user["role"]})

    def me(self):
        # user_id 由鉴权中间件设置到 request 上
        user_id = getattr(request, "user_id", None)
        if not user_id:
            return jsonify({"error": "未登录"}), 401
        user = storage.get_user_by_id(user_id)
        if not user:
            return jsonify({"error": "用户不存在"}), 404
        return jsonify({"id": user["id"], "username": user["username"], "role": user["role"]})

    def change_password(self):
        """登录用户自助修改密码。"""
        data = request.get_json(force=True, silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"error": "请求体必须是 JSON 对象"}), 400
        old_password = data.get("old_password") or ""
        new_password = data.get("new_password") or ""
        try:
            token = self.auth_service.change_password(request.user_id, old_password, new_password)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        # 旧 token 已因 token_version 递增而失效，这里返回当前会话的新 token
        return jsonify({"ok": True, "token": token})

    @staticmethod
    def _rate_limited(retry: int, action: str):
        resp = jsonify({"error": f"{action}过于频繁，请 {retry} 秒后再试"})
        resp.status_code = 429
        resp.headers["Retry-After"] = str(retry)
        return resp
