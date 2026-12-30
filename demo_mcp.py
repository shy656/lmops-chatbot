"""MCP 客户端 demo：接入官方的 filesystem MCP server，让 agent 能读文件。

一行工具代码都没写，却得到一堆文件操作工具 —— 这就是 MCP「接入别人的工具」。

用法：env\\Scripts\\python.exe demo_mcp.py
"""

import asyncio

from langchain_deepseek import ChatDeepSeek
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.prebuilt import create_react_agent
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from config.settings import Settings

TARGET_DIR = "D:/work"   # 授权 filesystem server 访问的目录


async def main():
    settings = Settings()
    llm = ChatDeepSeek(
        model=settings.deepseek_model,
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
    )

    # ① 配置 MCP server：用 npx 启动 filesystem server（本地 stdio 子进程）
    server_params = StdioServerParameters(
        command="npx",
        args=["-y", "@modelcontextprotocol/server-filesystem", TARGET_DIR],
    )

    # ② 连接 + 加载工具
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await load_mcp_tools(session)   # ← 别人的工具，变成 LangChain Tool
            print(f"加载到 {len(tools)} 个工具:", [t.name for t in tools])
            print("-" * 50)

            # ③ 用这些工具建一个 ReAct agent（和你的插件一模一样的用法）
            # 注意：MCP 工具是异步的，必须用 ainvoke（异步调用）
            agent = create_react_agent(llm, tools)
            result = await agent.ainvoke({
                "messages": [("human", f"列出 {TARGET_DIR} 目录下有哪些文件和文件夹")]
            })
            print(result["messages"][-1].content)


if __name__ == "__main__":
    asyncio.run(main())
