"""聊天相关的请求 / 响应数据结构。"""

from dataclasses import dataclass

# 用户单条消息长度上限（字符）
MAX_MESSAGE_CHARS = 8000
# 单次请求额外 system 提示词长度上限（字符）
MAX_SYSTEM_CHARS = 4000


@dataclass
class ChatRequest:
    """POST /chat 与 /chat/stream 的请求体。"""

    message: str
    session_id: int | None = None   # 会话 id，服务端据此取历史
    system: str | None = None       # 可选的额外系统提示词

    @classmethod
    def from_dict(cls, data: dict) -> "ChatRequest":
        """解析并校验请求体；不合法时抛 ValueError（handler 转成 400）。"""
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")

        message = data.get("message")
        if not isinstance(message, str):
            raise ValueError("message 必须是字符串")
        message = message.strip()
        if not message:
            raise ValueError("message 不能为空")
        if len(message) > MAX_MESSAGE_CHARS:
            raise ValueError(f"message 过长，最多 {MAX_MESSAGE_CHARS} 字符")

        session_id = data.get("session_id")
        if session_id is not None:
            if isinstance(session_id, bool) or not isinstance(session_id, int):
                raise ValueError("session_id 必须是整数或 null")

        system = data.get("system")
        if system is not None:
            if not isinstance(system, str):
                raise ValueError("system 必须是字符串或 null")
            if len(system) > MAX_SYSTEM_CHARS:
                raise ValueError(f"system 过长，最多 {MAX_SYSTEM_CHARS} 字符")
            system = system.strip() or None

        return cls(message=message, session_id=session_id, system=system)


@dataclass
class ChatResponse:
    """聊天响应体。"""

    reply: str
    model: str

    def to_dict(self) -> dict:
        return {"reply": self.reply, "model": self.model}
