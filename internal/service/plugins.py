"""插件：@tool 定义 + 工厂函数（根据目录元数据 + 配置实例化）。"""

import base64
import math
import random
import re
import string
from datetime import datetime

from langchain_core.tools import tool

_SAFE = {
    "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "log": math.log, "abs": abs, "round": round, "pi": math.pi, "e": math.e,
}

# ============ 内置工具（无需配置，开箱即用） ============


@tool
def get_current_time() -> str:
    """获取当前的日期和时间。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@tool
def calculator(expression: str) -> str:
    """计算数学表达式，例如 '12*34' 或 'sqrt(16)'。"""
    if not re.fullmatch(r"[0-9a-zA-Z+\-*/()., ]+", expression):
        return "表达式包含不允许的字符"
    try:
        return str(eval(expression, {"__builtins__": {}}, _SAFE))
    except Exception as e:
        return f"计算错误: {e}"


@tool
def random_number(min: int, max: int) -> str:
    """生成 min 到 max 之间的随机整数。"""
    return str(random.randint(int(min), int(max)))


@tool
def day_of_week(date: str) -> str:
    """查询某个日期是星期几，date 格式为 YYYY-MM-DD。"""
    weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    try:
        d = datetime.strptime(date.strip(), "%Y-%m-%d")
        return f"{date} 是 {weekdays[d.weekday()]}"
    except ValueError:
        return "日期格式不对，应为 YYYY-MM-DD"


@tool
def base64_codec(action: str, text: str) -> str:
    """对文本做 base64 编码或解码，action 是 'encode' 或 'decode'。"""
    try:
        if action == "encode":
            return base64.b64encode(text.encode("utf-8")).decode()
        if action == "decode":
            return base64.b64decode(text.encode("utf-8")).decode("utf-8")
        return "action 必须是 encode 或 decode"
    except Exception as e:
        return f"处理失败: {e}"


@tool
def random_password(length: int) -> str:
    """生成指定长度的随机密码（含大小写字母、数字和符号）。"""
    chars = string.ascii_letters + string.digits + "!@#$%^&*"
    return "".join(random.choice(chars) for _ in range(min(int(length), 64)))


# ============ 联网类工具（需配置 API Key） ============


def create_web_search(config: dict):
    """工厂：创建「联网搜索」工具（Bing）。"""
    api_key = config.get("api_key", "")
    endpoint = config.get("endpoint", "https://api.bing.microsoft.com/v7.0/search")

    @tool
    def web_search(query: str) -> str:
        """联网搜索，返回前几条搜索结果摘要。"""
        if not api_key:
            return "未配置搜索 API Key，请在插件中心配置"
        try:
            import requests
            resp = requests.get(
                endpoint,
                params={"q": query, "count": 5, "mkt": "zh-CN"},
                headers={"Ocp-Apim-Subscription-Key": api_key},
                timeout=10,
            )
            data = resp.json()
            items = data.get("webPages", {}).get("value", [])
            if not items:
                return "没有找到相关结果"
            return "\n".join(f"- {r['name']}: {r.get('snippet', '')}" for r in items[:5])
        except Exception as e:
            return f"搜索失败: {e}"

    return web_search


def create_weather(config: dict):
    """工厂：创建「天气查询」工具（OpenWeatherMap）。"""
    api_key = config.get("api_key", "")

    @tool
    def weather(city: str) -> str:
        """查询指定城市的实时天气。"""
        if not api_key:
            return "未配置天气 API Key，请在插件中心配置"
        try:
            import requests
            resp = requests.get(
                "https://api.openweathermap.org/data/2.5/weather",
                params={"q": city, "appid": api_key, "units": "metric", "lang": "zh_cn"},
                timeout=10,
            )
            data = resp.json()
            if data.get("cod") != 200:
                return f"查询失败: {data.get('message', '未知错误')}"
            desc = data["weather"][0]["description"]
            temp = data["main"]["temp"]
            return f"{city} 天气：{desc}，温度 {temp}°C"
        except Exception as e:
            return f"查询失败: {e}"

    return weather


# ============ 注册表 + 工厂 ============

_BUILTIN_TOOLS = {
    "get_current_time": get_current_time,
    "calculator": calculator,
    "random_number": random_number,
    "day_of_week": day_of_week,
    "base64_codec": base64_codec,
    "random_password": random_password,
}

_HTTP_API_FACTORIES = {
    "web_search": create_web_search,
    "weather": create_weather,
}


def create_plugin(item: dict, config: dict | None = None):
    """工厂函数：根据目录条目 + 用户配置，实例化一个工具。"""
    config = config or {}
    ptype = item.get("type", "builtin")

    if ptype == "builtin":
        t = _BUILTIN_TOOLS.get(item["id"])
        if t is None:
            raise ValueError(f"未注册的内置工具: {item['id']}")
        return t

    if ptype == "http_api":
        factory = _HTTP_API_FACTORIES.get(item["id"])
        if factory is None:
            raise ValueError(f"未注册的 API 工具: {item['id']}")
        return factory(config)

    raise ValueError(f"未知插件类型: {ptype}")
