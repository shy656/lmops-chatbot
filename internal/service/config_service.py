"""配置服务：平台运行时配置 + 用户个人偏好（存 SQLite，可热更新）。

与 config/settings.py（环境变量/密钥）的分工：
- settings.py 管「敏感、部署时定、改要重启」的（API key、JWT 密钥、默认限流阈值）
- 这里管「运行时、可热更新」的（平台默认参数、开关、注册与限流策略、个人偏好）

两层配置：
- 平台默认（settings 表，仅管理员可改）：temperature / max_tokens / system_prompt / auto_memory 等
- 个人偏好（user_settings 表，每个用户改自己的）：只保存显式覆盖项，NULL 表示沿用平台默认
"""

from dataclasses import dataclass

from injector import inject

from config.settings import Settings
from internal.service import storage

# 允许按用户覆盖的对话偏好（其余平台配置仅管理员可改）
PERSONAL_KEYS = ("temperature", "max_tokens", "system_prompt", "auto_memory")
MAX_SYSTEM_PROMPT_CHARS = 4000
# 平台级限流配置：(settings 表 key, 上限校验, 名称)
LIMIT_KEYS = (
    ("register_limit_per_hour", "每小时注册次数上限"),
    ("login_limit_per_15min", "15 分钟内登录尝试次数上限"),
    ("chat_limit_per_minute", "每分钟对话次数上限"),
)
# 文档与上传配额：(settings 表 key, 最小值, 最大值, 名称)
QUOTA_KEYS = (
    ("max_documents_per_user", 0, 100000, "单用户文档数量上限"),
    ("max_upload_mb", 1, 100, "单文件上传大小上限（MB）"),
    ("max_document_chars", 0, 5000000, "单文档字符数上限"),
)


def _safe_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def platform_defaults() -> dict:
    """平台默认的对话偏好（管理员可改，也是个人未设置时的回退值）。"""
    defaults = Settings()
    return {
        "temperature": _safe_float(storage.get_setting("temperature", "0.7"), 0.7),
        "max_tokens": _safe_int(
            storage.get_setting("max_tokens", str(defaults.deepseek_max_tokens)),
            defaults.deepseek_max_tokens,
        ),
        "system_prompt": storage.get_setting("system_prompt", "") or "",
        "auto_memory": storage.get_setting("auto_memory", "1") == "1",
    }


def resolve_effective_settings(user_id) -> dict:
    """某个用户实际生效的对话偏好：个人覆盖项优先，未设置的沿用平台默认。"""
    effective = platform_defaults()
    if not user_id:
        return effective
    row = storage.get_user_settings(user_id)
    if row.get("temperature") is not None:
        effective["temperature"] = float(row["temperature"])
    if row.get("max_tokens") is not None:
        effective["max_tokens"] = int(row["max_tokens"])
    if row.get("system_prompt") is not None:
        effective["system_prompt"] = row["system_prompt"]
    if row.get("auto_memory") is not None:
        effective["auto_memory"] = bool(row["auto_memory"])
    return effective


def register_allowed(settings=None) -> bool:
    """是否开放公开注册：运行时配置优先，没有配置时回退环境变量 ALLOW_REGISTER。"""
    s = settings or Settings()
    raw = storage.get_setting("allow_register")
    if raw is None:
        return bool(s.allow_register)
    return raw == "1"


def runtime_limit(key: str) -> int:
    """读取平台级限流阈值（次数/窗口，0 表示不限制）。"""
    default = max(0, int(getattr(Settings(), key, 0)))
    return max(0, _safe_int(storage.get_setting(key, str(default)), default))


def document_quotas() -> dict:
    """读取当前生效的文档与上传配额（管理员可热更新；0 表示不限制）。"""
    s = Settings()
    docs = _safe_int(storage.get_setting("max_documents_per_user", str(s.max_documents_per_user)), s.max_documents_per_user)
    upload_mb = _safe_int(storage.get_setting("max_upload_mb", str(s.max_upload_mb)), s.max_upload_mb)
    chars = _safe_int(storage.get_setting("max_document_chars", str(s.max_document_chars)), s.max_document_chars)
    return {
        "max_documents_per_user": max(0, docs),
        "max_upload_mb": max(1, upload_mb),
        "max_document_chars": max(0, chars),
    }


@inject
@dataclass
class ConfigService:
    """平台配置与个人偏好的校验、读取与更新。"""

    # ---------- 平台默认配置（仅管理员可改） ----------
    def get_all(self) -> dict:
        defaults = platform_defaults()
        return {
            "auto_memory": defaults["auto_memory"],
            "temperature": defaults["temperature"],
            "max_tokens": defaults["max_tokens"],
            "system_prompt": defaults["system_prompt"],
            "moderation_llm": storage.get_setting("moderation_llm", "0") == "1",
            "allow_register": register_allowed(),
            "register_limit_per_hour": runtime_limit("register_limit_per_hour"),
            "login_limit_per_15min": runtime_limit("login_limit_per_15min"),
            "chat_limit_per_minute": runtime_limit("chat_limit_per_minute"),
            **document_quotas(),
            "audit_retention_days": _safe_int(storage.get_setting("audit_retention_days", "30"), 30),
            "audit_max_rows": _safe_int(storage.get_setting("audit_max_rows", "5000"), 5000),
        }

    def update(self, data: dict) -> None:
        # 先把所有字段校验完再统一写入，避免前面字段已落库、后面校验失败导致配置半更新
        updates: dict[str, str] = {}
        if "auto_memory" in data:
            updates["auto_memory"] = "1" if data["auto_memory"] else "0"
        if "temperature" in data:
            t = float(data["temperature"])
            if not (0.0 <= t <= 2.0):
                raise ValueError("temperature 需在 0 ~ 2 之间")
            updates["temperature"] = str(t)
        if "max_tokens" in data:
            n = int(data["max_tokens"])
            if not (1 <= n <= 8192):
                raise ValueError("max_tokens 需在 1 ~ 8192 之间")
            updates["max_tokens"] = str(n)
        if "system_prompt" in data:
            updates["system_prompt"] = str(data["system_prompt"] or "")
        if "moderation_llm" in data:
            updates["moderation_llm"] = "1" if data["moderation_llm"] else "0"
        if "allow_register" in data:
            updates["allow_register"] = "1" if data["allow_register"] else "0"
        for key, label in LIMIT_KEYS:
            if key in data:
                n = int(data[key])
                if not (0 <= n <= 1000):
                    raise ValueError(f"{key}（{label}）需在 0 ~ 1000 之间（0 表示不限制）")
                updates[key] = str(n)
        for key, min_value, max_value, label in QUOTA_KEYS:
            if key in data:
                n = int(data[key])
                if not (min_value <= n <= max_value):
                    raise ValueError(f"{key}（{label}）需在 {min_value} ~ {max_value} 之间")
                updates[key] = str(n)
        if "audit_retention_days" in data:
            days = int(data["audit_retention_days"])
            if not (0 <= days <= 3650):
                raise ValueError("audit_retention_days 需在 0 ~ 3650 之间（0 表示不按天数清理）")
            updates["audit_retention_days"] = str(days)
        if "audit_max_rows" in data:
            max_rows = int(data["audit_max_rows"])
            if not (0 <= max_rows <= 10_000_000):
                raise ValueError("audit_max_rows 需在 0 ~ 10000000 之间（0 表示不限制条数）")
            updates["audit_max_rows"] = str(max_rows)
        for key, value in updates.items():
            storage.set_setting(key, value)

    # ---------- 个人偏好（每个用户只改自己的） ----------
    def get_personal(self, user_id: int) -> dict:
        row = storage.get_user_settings(user_id)
        overrides = {k: row.get(k) for k in PERSONAL_KEYS}
        if overrides.get("auto_memory") is not None:
            overrides["auto_memory"] = bool(overrides["auto_memory"])
        return {
            "overrides": overrides,
            "effective": resolve_effective_settings(user_id),
            "defaults": platform_defaults(),
        }

    def update_personal(self, user_id: int, data: dict) -> None:
        # 同样先全量校验再一次性写入，避免半更新
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        updates: dict = {}

        if "temperature" in data:
            raw = data["temperature"]
            if raw is None or raw == "":
                updates["temperature"] = None  # 清除覆盖，沿用平台默认
            else:
                if isinstance(raw, bool):
                    raise ValueError("temperature 需在 0 ~ 2 之间")
                t = float(raw)
                if not (0.0 <= t <= 2.0):
                    raise ValueError("temperature 需在 0 ~ 2 之间")
                updates["temperature"] = t

        if "max_tokens" in data:
            raw = data["max_tokens"]
            if raw is None or raw == "":
                updates["max_tokens"] = None
            else:
                if isinstance(raw, bool):
                    raise ValueError("max_tokens 需在 1 ~ 8192 之间")
                n = int(raw)
                if not (1 <= n <= 8192):
                    raise ValueError("max_tokens 需在 1 ~ 8192 之间")
                updates["max_tokens"] = n

        if "system_prompt" in data:
            raw = data["system_prompt"]
            prompt = "" if raw is None else str(raw).strip()
            if len(prompt) > MAX_SYSTEM_PROMPT_CHARS:
                raise ValueError(f"个人人设不能超过 {MAX_SYSTEM_PROMPT_CHARS} 字")
            # 留空 = 清除个人覆盖，沿用平台默认人设
            updates["system_prompt"] = prompt or None

        if "auto_memory" in data:
            raw = data["auto_memory"]
            if raw is None or raw == "":
                updates["auto_memory"] = None
            elif isinstance(raw, bool):
                updates["auto_memory"] = 1 if raw else 0
            else:
                raise ValueError("auto_memory 需为布尔值或 null")

        if updates:
            storage.update_user_settings(user_id, updates)

    def reset_personal(self, user_id: int) -> None:
        storage.delete_user_settings(user_id)
