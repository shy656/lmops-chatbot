"""聊天链路测试：参数校验、max_tokens 生效、上下文裁剪、工具循环与审计条件。"""

import json
from types import SimpleNamespace

from langchain_core.messages import AIMessage, ToolMessage

import internal.service.chat_service as cs_mod
from internal.service import storage
from internal.service.chat_service import ChatService


class FakeBoundLLM:
    def __init__(self, parent, tools_enabled=False):
        self.parent = parent
        self.tools_enabled = tools_enabled

    def bind_tools(self, tools):
        self.parent.bound_tools = tools
        return FakeBoundLLM(self.parent, True)

    def bind(self, **kwargs):
        self.parent.bind_kwargs.update(kwargs)
        return self

    def invoke(self, messages):
        parent = self.parent
        parent.invoke_log.append((self.tools_enabled, messages))
        if self.tools_enabled:
            if parent.always_tool:
                parent.rounds += 1
                return AIMessage(
                    content="",
                    tool_calls=[{"name": parent.tool_name, "args": {}, "id": f"call_{parent.rounds}"}],
                )
            if not any(isinstance(m, ToolMessage) for m in messages):
                parent.rounds += 1
                return AIMessage(
                    content="",
                    tool_calls=[{"name": parent.tool_name, "args": {}, "id": "call_1"}],
                )
            return AIMessage(content=parent.final_text)
        return AIMessage(content=parent.final_text)


class FakeGraphLLM:
    def __init__(self, tool_name="echo", final_text="最终回答", always_tool=False):
        self.tool_name = tool_name
        self.final_text = final_text
        self.always_tool = always_tool
        self.rounds = 0
        self.invoke_log = []
        self.bound_tools = None
        self.bind_kwargs = {}

    def bind(self, **kwargs):
        self.bind_kwargs = kwargs
        return FakeBoundLLM(self, False)

    def bind_tools(self, tools):
        self.bind_kwargs = {}
        self.bound_tools = tools
        return FakeBoundLLM(self, True)


class CountingTool:
    def __init__(self, name="echo", error=None):
        self.name = name
        self.error = error
        self.calls = 0

    def invoke(self, args):
        self.calls += 1
        if self.error:
            raise ValueError(self.error)
        return "ok"


class StubLLMFactory:
    """测试用工厂：无论哪个用户都返回同一个假模型。"""

    def __init__(self, llm):
        self.llm = llm

    def for_user(self, user_id):
        return self.llm


def make_chat_service(llm, tools):
    svc = ChatService(
        llm_factory=StubLLMFactory(llm),
        settings=SimpleNamespace(deepseek_api_key="test-key", deepseek_max_tokens=2048, deepseek_model="deepseek-chat"),
        rag_service=SimpleNamespace(
            retrieve_memories=lambda *a, **k: [],
            retrieve_hybrid=lambda *a, **k: [],
        ),
        mcp_tools=SimpleNamespace(get_tools=lambda: []),
    )
    svc._enabled_tools = lambda: tools
    return svc


def test_chat_request_validation_returns_400(client, register, login):
    register("alice")
    token = login("alice")
    headers = {"Authorization": f"Bearer {token}"}

    bad_payloads = [
        {"message": None},
        {"message": 123},
        {"message": ""},
        {},
        {"message": "x" * 8001},
        {"message": "hi", "session_id": "abc"},
        {"message": "hi", "session_id": True},
        {"message": "hi", "system": 123},
        {"message": "hi", "system": "s" * 4001},
    ]
    for payload in bad_payloads:
        for path in ("/chat", "/chat/stream"):
            r = client.post(path, headers=headers, json=payload)
            assert r.status_code == 400, (path, payload if len(str(payload)) < 80 else "long", r.status_code)

    # 请求体是数组也要 400
    r = client.post("/chat", headers=headers, json=["hi"])
    assert r.status_code == 400


def test_max_tokens_and_temperature_reach_real_request(monkeypatch):
    """回归：bind_tools 会丢掉之前 bind 的参数，必须确认它们真的进了请求 payload。"""
    from langchain_deepseek import ChatDeepSeek

    captured = {}

    class _Stop(Exception):
        pass

    orig = ChatDeepSeek._get_request_payload

    def spy(self, input_, *, stop=None, **kwargs):
        payload = orig(self, input_, stop=stop, **kwargs)
        captured.update(
            max_tokens=payload.get("max_tokens"),
            temperature=payload.get("temperature"),
            tools=len(payload.get("tools") or []),
        )
        raise _Stop()

    monkeypatch.setattr(ChatDeepSeek, "_get_request_payload", spy)
    storage.set_setting("temperature", "0.3")
    storage.set_setting("max_tokens", "60")

    real_llm = ChatDeepSeek(model="deepseek-chat", api_key="test-key", base_url="http://127.0.0.1:9")
    svc = ChatService(
        llm_factory=StubLLMFactory(real_llm),
        settings=SimpleNamespace(deepseek_api_key="test-key", deepseek_max_tokens=2048, deepseek_model="deepseek-chat"),
        rag_service=SimpleNamespace(
            retrieve_memories=lambda *a, **k: [],
            retrieve_hybrid=lambda *a, **k: [],
        ),
        mcp_tools=SimpleNamespace(get_tools=lambda: []),
    )
    try:
        svc.chat(1, "hi")
    except Exception:
        pass

    assert captured["max_tokens"] == 60
    assert captured["temperature"] == 0.3
    assert captured["tools"] > 0


def test_history_trim_by_count_and_chars(monkeypatch):
    monkeypatch.setattr(cs_mod, "MAX_HISTORY_MESSAGES", 4)
    monkeypatch.setattr(cs_mod, "MAX_HISTORY_CHARS", 1000)
    history = []
    for i in range(10):
        history.append({"role": "user", "content": f"问{i}"})
        history.append({"role": "assistant", "content": f"答{i}"})
    kept = cs_mod._trim_history(history)
    assert len(kept) == 4
    assert kept[0]["role"] == "user"
    assert [m["content"] for m in kept] == ["问8", "答8", "问9", "答9"]

    # 字符预算：每条 10 字符，最多 25 → 从新往旧保留 2 条，且开头不是孤立助手消息
    monkeypatch.setattr(cs_mod, "MAX_HISTORY_MESSAGES", 100)
    monkeypatch.setattr(cs_mod, "MAX_HISTORY_CHARS", 25)
    hist2 = [
        {"role": "user", "content": "0123456789"},
        {"role": "assistant", "content": "abcdefghij"},
        {"role": "user", "content": "ABCDEFGHIJ"},
        {"role": "assistant", "content": "klmnopqrst"},
    ]
    kept2 = cs_mod._trim_history(hist2)
    assert [m["content"] for m in kept2] == ["ABCDEFGHIJ", "klmnopqrst"]


def test_audit_only_when_tool_used_or_failed():
    # 1) 纯对话不记审计
    svc_plain = make_chat_service(FakeGraphLLM(), [])
    svc_plain.chat(1, "你好")
    with storage.db() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM audit_logs").fetchone()["n"] == 0

    # 2) 调用了工具：记审计且 tool_calls 有内容
    tool = CountingTool("echo")
    svc_tool = make_chat_service(FakeGraphLLM(tool_name="echo"), [tool])
    resp = svc_tool.chat(1, "用工具")
    assert resp.reply == "最终回答"
    rows = storage.list_audit_logs(user_id=1)[0]
    assert len(rows) == 1
    assert rows[0]["status"] == "success"
    assert json.loads(rows[0]["tool_calls"]) == ["echo"]

    # 3) 模型异常：即使没调用工具也要记一条 error
    class BoomLLM:
        def bind(self, **kwargs):
            return self

        def invoke(self, messages):
            raise RuntimeError("模型炸了")

    svc_boom = make_chat_service(BoomLLM(), [])
    try:
        svc_boom.chat(2, "hi")
        raise AssertionError("应该抛异常")
    except RuntimeError:
        pass
    rows2 = storage.list_audit_logs(user_id=2)[0]
    assert len(rows2) == 1
    assert rows2[0]["status"] == "error"
    assert "模型炸了" in rows2[0]["final_output"]


def test_unknown_tool_and_tool_exception_isolated():
    # 未知工具：生成错误 ToolMessage，不崩溃，模型还能继续作答
    ghost_llm = FakeGraphLLM(tool_name="ghost")
    svc = make_chat_service(ghost_llm, [CountingTool("echo")])
    assert svc.chat(1, "调个不存在的工具").reply == "最终回答"
    second_call_msgs = ghost_llm.invoke_log[1][1]
    assert any(isinstance(m, ToolMessage) and "不存在" in m.content for m in second_call_msgs)

    # 工具异常：被隔离成错误文本，模型还能作答
    bad_tool = CountingTool("echo", error="工具炸了")
    svc2 = make_chat_service(FakeGraphLLM(tool_name="echo"), [bad_tool])
    assert svc2.chat(1, "调会炸的工具").reply == "最终回答"
    assert bad_tool.calls == 1


def test_tool_round_limit(monkeypatch):
    monkeypatch.setattr(cs_mod, "MAX_TOOL_ROUNDS", 2)
    tool = CountingTool("echo")
    svc = make_chat_service(FakeGraphLLM(tool_name="echo", always_tool=True), [tool])
    resp = svc.chat(1, "一直调工具")
    assert resp.reply == "最终回答"
    assert tool.calls == 2
