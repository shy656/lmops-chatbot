"""MCP 工具接入：后台常驻事件循环，加载多个 MCP server，对外提供「同步」工具。

为什么这么绕：MCP 客户端是异步的（工具只有 async 版本），而 llmops 的聊天图是同步的（invoke）。
所以用「后台线程 + 常驻事件循环」桥接：异步 MCP 工具在后台循环里执行，对外包成同步工具。
"""

import asyncio
import logging
import os
import sys
import threading
from pathlib import Path

from langchain_core.tools import StructuredTool

logger = logging.getLogger(__name__)

# 项目根目录（mcp_tools.py 在 internal/service/ 下，上两级是根目录）
_BASE_DIR = Path(__file__).resolve().parents[2]


class McpToolProvider:
    """加载多个 MCP server 的工具，转成同步工具供聊天使用。"""

    TARGET_DIR = "D:/work"

    # 要连接的 MCP server 列表：command + args（+ 可选 env）
    SERVERS = [
        # 官方 filesystem server（读文件）
        {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", TARGET_DIR]},
        # 自制的 server（my_server.py，用当前 venv 的 python 启动）
        {"command": sys.executable, "args": [str(_BASE_DIR / "my_server.py")]},
    ]

    def __init__(self):
        self._loop = None
        self._thread = None
        self._tools = []
        self._error = None
        self._sessions = []

    def start(self):
        """启动后台事件循环并加载所有 MCP 工具（应用启动时调一次）。"""
        if self._thread is not None:
            return
        if os.getenv("ENABLE_MCP", "1") == "0":
            self._error = "已通过 ENABLE_MCP=0 禁用"
            logger.info("MCP 工具已禁用（ENABLE_MCP=0）")
            return
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        try:
            fut = asyncio.run_coroutine_threadsafe(self._init(), self._loop)
            fut.result(timeout=120)   # 首次 npx 可能要从网络下载，给足时间
        except Exception as e:
            self._error = str(e)   # 失败降级：没有 MCP 工具，但不影响主流程
            logger.exception("MCP 工具加载失败，已降级为不带 MCP 工具运行")

    async def _init(self):
        from langchain_mcp_adapters.tools import load_mcp_tools
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        all_tools = []
        for cfg in self.SERVERS:
            params = StdioServerParameters(
                command=cfg["command"],
                args=cfg["args"],
                env=cfg.get("env"),
            )
            # 常驻连接：手动 __aenter__ 后不关闭，让 session 一直在后台循环里活着
            cm = stdio_client(params)
            read, write = await cm.__aenter__()
            session = ClientSession(read, write)
            await session.__aenter__()
            await session.initialize()
            all_tools.extend(await load_mcp_tools(session))
            self._sessions.append((cm, session))   # 保持存活，别关

        self._tools = [self._to_sync(t) for t in all_tools]

    def _to_sync(self, async_tool):
        """把一个异步 MCP 工具包成同步工具（同步里提交到后台循环执行）。"""
        loop = self._loop

        def sync_func(**kwargs):
            fut = asyncio.run_coroutine_threadsafe(async_tool.ainvoke(kwargs), loop)
            return fut.result(timeout=60)

        return StructuredTool.from_function(
            name=async_tool.name,
            description=async_tool.description,
            func=sync_func,
            args_schema=async_tool.args_schema,
        )

    def get_tools(self):
        return list(self._tools)

    @property
    def status(self):
        if self._error:
            return f"加载失败: {self._error}"
        if self._tools:
            return f"已加载 {len(self._tools)} 个 MCP 工具"
        return "未启动"
