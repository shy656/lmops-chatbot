"""一个自制的 MCP server。

server 端用法：python my_server.py（启动后监听 stdio，等 client 连）
client 端用法：StdioServerParameters(command="python", args=["my_server.py"])
"""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("我的工具箱")


@mcp.tool()
def add(a: int, b: int) -> int:
    """两个整数相加"""
    return a + b


@mcp.resource("info://version")
def version() -> str:
    """软件版本号（资源：给模型读的数据，不是工具）"""
    return "v1.0.0"


if __name__ == "__main__":
    mcp.run()   # 默认 stdio（本地进程）
