"""配置服务：运行时配置的读取与更新（存 SQLite settings 表，可热更新）。"""

from dataclasses import dataclass

from injector import inject

from config.settings import Settings
from internal.service import storage


@inject
@dataclass
class ConfigService:
    """统一管理可动态修改的运行时配置。

    与 config/settings.py（环境变量/密钥）的分工：
    - settings.py 管「敏感、部署时定、改要重启」的（API key、JWT 密钥）
    - 这里管「运行时、用户可改、热更新」的（temperature、开关、prompt）
    """

    def get_all(self) -> dict:
        return {
            "auto_memory": storage.get_setting("auto_memory", "1") == "1",
            "temperature": float(storage.get_setting("temperature", "0.7")),
            "max_tokens": int(
                storage.get_setting("max_tokens", str(Settings().deepseek_max_tokens))
            ),
            "system_prompt": storage.get_setting("system_prompt", ""),
            "moderation_llm": storage.get_setting("moderation_llm", "0") == "1",
            "audit_retention_days": int(storage.get_setting("audit_retention_days", "30")),
            "audit_max_rows": int(storage.get_setting("audit_max_rows", "5000")),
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
