"""鉴权中间件：全局 JWT 校验（before_request）+ 角色权限装饰器。"""

import jwt
from functools import wraps

from flask import jsonify, make_response, request

from config.settings import Settings
from internal.service import storage

# 无需登录的路径白名单
PUBLIC_PATHS = {"/", "/ping", "/auth/config", "/auth/register", "/auth/login", "/favicon.svg"}
PUBLIC_PREFIXES = ("/static/", "/assets/")


def authenticate():
    """注册到 app.before_request，对所有请求做 JWT 校验。"""
    # 白名单页面 + 静态资源（否则登录页的 css/js 也会被 401 拦截）
    if request.path in PUBLIC_PATHS or request.path.startswith(PUBLIC_PREFIXES):
        return None

    # 优先使用 X-Auth-Token：部分云网关会占用 / 覆盖标准的 Authorization 头
    token = request.headers.get("X-Auth-Token", "").strip()
    if not token:
        token = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    if not token:
        return make_response(jsonify({"error": "未登录"}), 401)

    try:
        payload = jwt.decode(token, Settings().secret_key, algorithms=["HS256"])
        user_id = payload["user_id"]   # 挂到 request，后续接口用
    except jwt.ExpiredSignatureError:
        return make_response(jsonify({"error": "登录已过期"}), 401)
    except jwt.InvalidTokenError:
        return make_response(jsonify({"error": "token 无效"}), 401)

    # 账号已被删除/禁用时，已签发的 token 立即失效
    user = storage.get_user_by_id(user_id)
    if not user:
        return make_response(jsonify({"error": "账号不存在，请重新登录"}), 401)
    if not user.get("is_active", 1):
        return make_response(jsonify({"error": "账号已被禁用，请联系管理员"}), 401)
    # 改密 / 重置密码 / 禁用后 token_version 递增，旧 token 立即失效
    if int(payload.get("tv", 0)) != int(user.get("token_version") or 0):
        return make_response(jsonify({"error": "登录状态已失效，请重新登录"}), 401)
    request.user_id = user_id

    return None


def role_required(*roles):
    """要求当前用户属于指定角色（如 'admin'），否则 403。"""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            user = storage.get_user_by_id(getattr(request, "user_id", None))
            if not user or user["role"] not in roles:
                return make_response(jsonify({"error": "无权限"}), 403)
            return f(*args, **kwargs)
        return wrapper
    return decorator
