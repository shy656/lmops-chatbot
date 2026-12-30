"""插件目录：描述所有可用插件（单机版，元数据写死在代码里）。"""

PLUGIN_CATALOG = [
    {
        "id": "get_current_time",
        "name": "当前时间",
        "description": "获取当前的日期和时间",
        "category": "工具",
        "icon": "🕐",
        "type": "builtin",
        "config_schema": {},
    },
    {
        "id": "calculator",
        "name": "计算器",
        "description": "计算数学表达式，如 12*34 或 sqrt(16)",
        "category": "工具",
        "icon": "🧮",
        "type": "builtin",
        "config_schema": {},
    },
    {
        "id": "random_number",
        "name": "随机数",
        "description": "生成指定范围内的随机整数",
        "category": "工具",
        "icon": "🎲",
        "type": "builtin",
        "config_schema": {},
    },
    {
        "id": "day_of_week",
        "name": "查星期几",
        "description": "查询某个日期是星期几（日期格式 YYYY-MM-DD）",
        "category": "工具",
        "icon": "📅",
        "type": "builtin",
        "config_schema": {},
    },
    {
        "id": "base64_codec",
        "name": "Base64 编解码",
        "description": "对文本做 base64 编码或解码",
        "category": "工具",
        "icon": "🔐",
        "type": "builtin",
        "config_schema": {},
    },
    {
        "id": "random_password",
        "name": "随机密码",
        "description": "生成指定长度的随机密码",
        "category": "工具",
        "icon": "🔑",
        "type": "builtin",
        "config_schema": {},
    },
    {
        "id": "web_search",
        "name": "联网搜索",
        "description": "联网搜索，返回前几条结果摘要（Bing）",
        "category": "联网",
        "icon": "🌐",
        "type": "http_api",
        "config_schema": {
            "api_key": {"type": "string", "label": "Bing API Key", "placeholder": "填入 Bing Search API Key"},
            "endpoint": {"type": "string", "label": "接口地址", "default": "https://api.bing.microsoft.com/v7.0/search"},
        },
    },
    {
        "id": "weather",
        "name": "天气查询",
        "description": "查询指定城市的实时天气（OpenWeatherMap）",
        "category": "联网",
        "icon": "🌤️",
        "type": "http_api",
        "config_schema": {
            "api_key": {"type": "string", "label": "OpenWeatherMap API Key", "placeholder": "填入 OpenWeatherMap Key"},
        },
    },
]


def get_catalog_item(plugin_id: str) -> dict | None:
    """按 id 查目录条目，找不到返回 None。"""
    for item in PLUGIN_CATALOG:
        if item["id"] == plugin_id:
            return item
    return None
