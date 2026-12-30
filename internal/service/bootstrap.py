"""启动时按环境变量预置账号（公网演示部署用，可重复执行、幂等）。

默认不设置这些环境变量时不会创建任何账号，本地开发行为不变。
- ADMIN_USERNAME / ADMIN_PASSWORD：管理员账号（可访问设置、审计、用量统计）
- DEMO_USERNAME / DEMO_PASSWORD：普通演示账号（分享给访客登录使用）
"""

import logging
import os
import re

from werkzeug.security import generate_password_hash

from internal.service import storage

logger = logging.getLogger(__name__)


def _password_ok(password: str) -> bool:
    return (
        len(password) >= 10
        and bool(re.search(r"[a-zA-Z]", password))
        and bool(re.search(r"\d", password))
    )


def ensure_bootstrap_users() -> None:
    specs = [
        ("管理员", os.getenv("ADMIN_USERNAME", "").strip(), os.getenv("ADMIN_PASSWORD", ""), "admin"),
        ("演示", os.getenv("DEMO_USERNAME", "").strip(), os.getenv("DEMO_PASSWORD", ""), "user"),
    ]
    for label, username, password, role in specs:
        if not username or not password:
            continue
        try:
            if storage.get_user_by_username(username):
                continue
            if not _password_ok(password):
                logger.warning("预置%s账号失败：密码需至少 10 位且包含字母和数字", label)
                continue
            storage.create_user(username, generate_password_hash(password), role)
            logger.info("已预置%s账号：%s", label, username)
        except Exception:
            logger.exception("预置%s账号失败（username=%s）", label, username)
