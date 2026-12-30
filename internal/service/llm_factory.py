"""按用户创建 LLM 客户端：优先使用用户自己配置的 API Key，未配置时按规则回退或报错。"""

from langchain_deepseek import ChatDeepSeek

from config.settings import Settings
from internal.service import key_vault, storage


class MissingApiKeyError(RuntimeError):
    """用户未配置可用的 API Key。"""


class LLMFactory:
    """根据 user_id 构造 ChatDeepSeek；密钥不落日志、不跨用户复用。"""

    def __init__(self, settings: Settings):
        self.settings = settings

    def for_user(self, user_id: int) -> ChatDeepSeek:
        api_key = self._resolve_api_key(user_id)
        return ChatDeepSeek(
            model=self.settings.deepseek_model,
            api_key=api_key,
            base_url=self.settings.deepseek_base_url,
        )

    def _resolve_api_key(self, user_id: int) -> str:
        # 1) 用户自己保存的 Key 优先
        row = storage.get_user_api_key(user_id, "deepseek") if user_id else None
        if row:
            try:
                return key_vault.decrypt_api_key(row["key_ciphertext"])
            except ValueError as e:
                raise MissingApiKeyError(str(e)) from e

        # 2) 管理员或关闭「必须自带 Key」时，可回退到环境变量里的平台 Key
        platform_key = self.settings.deepseek_api_key
        if platform_key:
            user = storage.get_user_by_id(user_id) if user_id else None
            is_admin = bool(user and user.get("role") == "admin")
            if is_admin or not getattr(self.settings, "require_user_api_key", True):
                return platform_key

        raise MissingApiKeyError("请先在「设置」中填写你的 DeepSeek API Key")
