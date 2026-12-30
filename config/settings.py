"""应用配置：从环境变量 / .env 文件读取。"""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

# 加载项目根目录下的 .env（不会覆盖已存在的环境变量）
load_dotenv()


@dataclass(frozen=True)
class Settings:
    """全局配置项。"""

    deepseek_api_key: str | None = os.getenv("DEEPSEEK_API_KEY")
    deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    deepseek_max_tokens: int = int(os.getenv("DEEPSEEK_MAX_TOKENS", "4096"))
    zhipu_api_key: str | None = os.getenv("ZHIPU_API_KEY")
    zhipu_base_url: str = os.getenv("ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4/")
    zhipu_embedding_model: str = os.getenv("ZHIPU_EMBEDDING_MODEL", "embedding-2")
    # DeepSeek 价格（元 / 百万 token），用于估算 token 成本；按官网最新价格在 .env 中调整
    deepseek_price_input_per_m: float = float(os.getenv("DEEPSEEK_PRICE_INPUT_PER_M", "2.0"))
    deepseek_price_cache_input_per_m: float = float(os.getenv("DEEPSEEK_PRICE_CACHE_INPUT_PER_M", "0.5"))
    deepseek_price_output_per_m: float = float(os.getenv("DEEPSEEK_PRICE_OUTPUT_PER_M", "8.0"))
    secret_key: str = os.getenv("SECRET_KEY", "dev-secret-key-change-me-0123456789abcdefghijklmnopqrstuvwxyz")
    token_expire_hours: int = int(os.getenv("TOKEN_EXPIRE_HOURS", "24"))
