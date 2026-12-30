"""依赖注入模块：把配置与第三方客户端注册到 injector。"""

from injector import Module, provider, singleton
from langchain_deepseek import ChatDeepSeek

from config.settings import Settings
from internal.service.mcp_tools import McpToolProvider
from internal.service.rag_service import RagService


class AppModule(Module):
    """应用依赖注入模块。"""

    @singleton
    @provider
    def provide_settings(self) -> Settings:
        return Settings()

    @singleton
    @provider
    def provide_llm(self, settings: Settings) -> ChatDeepSeek:
        # DeepSeek 走 OpenAI 兼容接口，用 LangChain 的 ChatDeepSeek（支持 bind_tools / with_structured_output）
        return ChatDeepSeek(
            model=settings.deepseek_model,
            api_key=settings.deepseek_api_key or "MISSING_API_KEY",
            base_url=settings.deepseek_base_url,
        )

    @singleton
    @provider
    def provide_rag_service(self, settings: Settings) -> RagService:
        return RagService(settings)

    @singleton
    @provider
    def provide_mcp_tools(self) -> McpToolProvider:
        # 启动后台事件循环，加载 filesystem MCP server 的工具（失败会降级，不影响主流程）
        provider = McpToolProvider()
        provider.start()
        return provider
