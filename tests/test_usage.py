"""Token 用量统计测试：用量提取、成本估算、聊天记录写入、接口权限与隔离。"""

from types import SimpleNamespace

from langchain_core.messages import AIMessage

from internal.service import storage
from internal.service.chat_service import ChatService
from internal.service.usage import estimate_cost, price_info, summarize, usage_from_message


class _StubLLMFactory:
    def __init__(self, llm):
        self.llm = llm

    def for_user(self, user_id):
        return self.llm


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


class _FakeLLM:
    """返回带 usage_metadata 的假模型（只用于非流式对话）。"""

    def __init__(self, usage):
        self.usage = usage

    def bind(self, **kwargs):
        return self

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        return AIMessage(content="你好", usage_metadata=self.usage)


def test_usage_from_message_variants():
    msg = AIMessage(
        content="x",
        usage_metadata={
            "input_tokens": 100, "output_tokens": 50, "total_tokens": 150,
            "input_token_details": {"cache_read": 20},
        },
    )
    assert usage_from_message(msg) == {"prompt_tokens": 100, "completion_tokens": 50, "cached_tokens": 20}

    # 没有 usage_metadata 时回退 response_metadata.token_usage（DeepSeek 原始字段）
    raw = AIMessage(
        content="x",
        response_metadata={"token_usage": {"prompt_tokens": 7, "completion_tokens": 4, "prompt_cache_hit_tokens": 3}},
    )
    assert usage_from_message(raw) == {"prompt_tokens": 7, "completion_tokens": 4, "cached_tokens": 3}

    # 两者都没有：返回 None，不报错
    assert usage_from_message(AIMessage(content="x")) is None


def test_summarize_and_estimate_cost():
    entries = [
        {"prompt_tokens": 100, "completion_tokens": 50, "cached_tokens": 20},
        {"prompt_tokens": 300, "completion_tokens": 100, "cached_tokens": 300},
    ]
    s = summarize(entries)
    assert s == {"prompt_tokens": 400, "completion_tokens": 150, "cached_tokens": 320, "total_tokens": 550}

    settings = SimpleNamespace(
        deepseek_price_input_per_m=2.0,
        deepseek_price_cache_input_per_m=0.5,
        deepseek_price_output_per_m=8.0,
    )
    # 未命中输入 (400-320)=80 * 2 + 命中 320 * 0.5 + 输出 150 * 8 = 160 + 160 + 1200 = 1520 / 1e6
    assert estimate_cost(settings, 400, 150, 320) == round(1520 / 1_000_000, 6)
    # 缓存数超过输入数时不产生负数
    assert estimate_cost(settings, 10, 0, 999) == round(10 * 0.5 / 1_000_000, 6)

    info = price_info(settings)
    assert info["currency"] == "CNY" and info["input_per_m"] == 2.0 and info["output_per_m"] == 8.0


def test_chat_records_token_usage_without_session():
    settings = SimpleNamespace(
        deepseek_api_key="test-key", deepseek_max_tokens=2048, deepseek_model="deepseek-chat",
        deepseek_price_input_per_m=2.0, deepseek_price_cache_input_per_m=0.5, deepseek_price_output_per_m=8.0,
    )
    llm = _FakeLLM({"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500,
                    "input_token_details": {"cache_read": 200}})
    svc = ChatService(
        llm_factory=_StubLLMFactory(llm), settings=settings,
        rag_service=SimpleNamespace(retrieve_memories=lambda *a, **k: [], retrieve_hybrid=lambda *a, **k: []),
        mcp_tools=SimpleNamespace(get_tools=lambda: []),
    )
    svc._enabled_tools = lambda: []

    # 不带 session_id 的一次性调用也要记录用量
    assert svc.chat(42, "你好").reply == "你好"

    summary = storage.get_usage_summary(user_id=42)
    assert summary["requests"] == 1
    assert summary["prompt_tokens"] == 1000 and summary["completion_tokens"] == 500
    assert summary["cached_tokens"] == 200 and summary["total_tokens"] == 1500
    # (800*2 + 200*0.5 + 500*8)/1e6 = (1600+100+4000)/1e6 = 0.0057
    assert abs(summary["cost"] - 0.0057) < 1e-9

    kinds = storage.get_usage_by_kind(user_id=42)
    assert len(kinds) == 1 and kinds[0]["kind"] == "chat"


def test_usage_endpoints_scoping_and_admin(client, register, login):
    register("alice")   # 第一个注册的是管理员
    register("bob")
    ha, hb = _auth(login("alice")), _auth(login("bob"))
    alice_id = storage.get_user_by_username("alice")["id"]
    bob_id = storage.get_user_by_username("bob")["id"]

    storage.add_token_usage(alice_id, None, "chat", "deepseek-chat", 1000, 500, 0, 1500, 0.006)
    storage.add_token_usage(alice_id, 1, "memory", "deepseek-chat", 200, 100, 0, 300, 0.0012)
    storage.add_token_usage(bob_id, None, "chat", "deepseek-chat", 100, 50, 10, 150, 0.00057)

    # 普通用户 /usage/me 只看自己；传 user_id 也不能越权看别人
    r = client.get("/usage/me", headers=hb)
    assert r.status_code == 200
    data = r.get_json()
    assert data["summary"]["requests"] == 1
    assert data["summary"]["total_tokens"] == 150
    assert data["by_kind"] == [dict(data["by_kind"][0], kind="chat", requests=1)]
    assert "by_user" not in data
    assert data["pricing"]["currency"] == "CNY"
    assert client.get(f"/usage/me?user_id={alice_id}", headers=hb).get_json()["summary"]["total_tokens"] == 150

    # 普通用户不能访问全站 /usage
    assert client.get("/usage", headers=hb).status_code == 403

    # 管理员看全站汇总 + 按用户拆分
    r = client.get("/usage", headers=ha)
    assert r.status_code == 200
    all_data = r.get_json()
    assert all_data["summary"]["requests"] == 3
    assert all_data["summary"]["total_tokens"] == 1950
    by_user = {u["username"]: u for u in all_data["by_user"]}
    assert by_user["alice"]["requests"] == 2 and by_user["alice"]["total_tokens"] == 1800
    assert by_user["bob"]["requests"] == 1 and by_user["bob"]["total_tokens"] == 150

    # 管理员按 user_id 筛选
    r = client.get(f"/usage?user_id={bob_id}", headers=ha)
    assert r.status_code == 200
    assert r.get_json()["summary"]["total_tokens"] == 150

    # 参数校验
    assert client.get("/usage?days=0", headers=ha).status_code == 400
    assert client.get("/usage?days=abc", headers=ha).status_code == 400
    assert client.get("/usage?days=366", headers=ha).status_code == 400
    assert client.get("/usage?user_id=abc", headers=ha).status_code == 400

    # 时间范围：把 alice 的记录改成 90 天前，days=30 就看不到
    with storage.db() as conn:
        conn.execute(
            "UPDATE token_usage SET created_at = datetime('now', 'localtime', '-90 days') WHERE user_id = ?",
            (alice_id,),
        )
    r = client.get("/usage?days=30", headers=ha)
    assert r.get_json()["summary"]["requests"] == 1
    assert r.get_json()["summary"]["total_tokens"] == 150
    # days=365 仍能看到
    assert client.get("/usage?days=365", headers=ha).get_json()["summary"]["requests"] == 3
