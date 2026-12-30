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
    # 是否开放公开注册（公网演示时可设为 0，仅允许预置账号登录）
    allow_register: bool = os.getenv("ALLOW_REGISTER", "1") == "1"
    # 普通用户是否必须填写自己的 DeepSeek API Key 才能对话（管理员始终可回退平台 Key）
    require_user_api_key: bool = os.getenv("REQUIRE_USER_API_KEY", "1") == "1"
    # 普通用户是否必须填写自己的智谱 Key 才能启用向量检索；关闭或管理员可回退平台 Key，否则降级关键词检索
    require_user_zhipu_key: bool = os.getenv("REQUIRE_USER_ZHIPU_KEY", "1") == "1"
    # 文档与上传配额默认值（管理员可在运行时修改）：单用户文档数上限、单文件上传大小上限(MB)、单文档字符上限；0 表示不限制
    max_documents_per_user: int = int(os.getenv("MAX_DOCUMENTS_PER_USER", "50"))
    max_upload_mb: int = int(os.getenv("MAX_UPLOAD_MB", "10"))
    max_document_chars: int = int(os.getenv("MAX_DOCUMENT_CHARS", "200000"))
    # 限流阈值（次数/窗口，0 表示不限制）：注册按 IP 每小时、登录按 IP+用户名每 15 分钟、对话按用户每分钟
    register_limit_per_hour: int = int(os.getenv("REGISTER_LIMIT_PER_HOUR", "5"))
    login_limit_per_15min: int = int(os.getenv("LOGIN_LIMIT_PER_15MIN", "20"))
    chat_limit_per_minute: int = int(os.getenv("CHAT_LIMIT_PER_MINUTE", "30"))
    # 是否信任反向代理的 X-Forwarded-For（部署在网关/负载均衡后面时设为 1，否则客户端可伪造 IP）
    trust_proxy: bool = os.getenv("TRUST_PROXY", "0") == "1"
