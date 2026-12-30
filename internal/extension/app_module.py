"""依赖注入模块：把配置与第三方客户端注册到 injector。"""

from injector import Module, provider, singleton

from config.settings import Settings
from internal.service.llm_factory import LLMFactory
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
    def provide_llm_factory(self, settings: Settings) -> LLMFactory:
        # 不再全局共享一个 ChatDeepSeek：按请求用户取自己的 Key 构造客户端
        return LLMFactory(settings)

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
