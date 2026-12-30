"""鉴权控制器：注册、登录、当前用户。"""

from dataclasses import dataclass

from flask import jsonify, request
from injector import inject

from internal.service import storage
from internal.service.auth_service import AuthService


@inject
@dataclass
class AuthHandler:
    """鉴权控制器。"""

    auth_service: AuthService

    def register(self):
        data = request.get_json(force=True, silent=True) or {}
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        try:
            user_id = self.auth_service.register(username, password)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"id": user_id, "username": username}), 201

    def login(self):
        data = request.get_json(force=True, silent=True) or {}
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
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
