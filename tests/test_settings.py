"""个人偏好设置与平台配置（开放注册、限流配置）测试。"""

from types import SimpleNamespace

from langchain_core.messages import AIMessage

import internal.service.chat_service as cs_mod
from internal.service import storage
from internal.service.chat_service import ChatService
from internal.service.config_service import resolve_effective_settings


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _admin_and_user(client, register, login):
    register("alice")
    register("bob")
    return _auth(login("alice")), _auth(login("bob"))


class _FakeLLM:
    """最小模型桩：记录 bind 参数和收到的消息，直接返回固定回答。"""

    def __init__(self, reply="好的"):
        self.reply = reply
        self.bind_kwargs = {}
        self.messages = None

    def bind(self, **kwargs):
        self.bind_kwargs = kwargs
        return self

    def invoke(self, messages):
        self.messages = messages
        return AIMessage(content=self.reply)


class _StubFactory:
    def __init__(self, llm):
        self.llm = llm

    def for_user(self, user_id):
        return self.llm


def _make_service(llm):
    svc = ChatService(
        llm_factory=_StubFactory(llm),
        settings=SimpleNamespace(deepseek_api_key="test-key", deepseek_max_tokens=2048, deepseek_model="deepseek-chat"),
        rag_service=SimpleNamespace(
            retrieve_memories=lambda *a, **k: [],
            retrieve_hybrid=lambda *a, **k: [],
        ),
        mcp_tools=SimpleNamespace(get_tools=lambda: []),
    )
    svc._enabled_tools = lambda: []
    return svc


def test_personal_settings_defaults_overrides_and_reset(client, register, login):
    ha, hb = _admin_and_user(client, register, login)
    alice_id = storage.get_user_by_username("alice")["id"]
    bob_id = storage.get_user_by_username("bob")["id"]

    # 未设置时全部沿用平台默认
    r = client.get("/settings/me", headers=hb)
    data = r.get_json()
    assert r.status_code == 200
    assert data["overrides"] == {
        "temperature": None, "max_tokens": None, "system_prompt": None, "auto_memory": None,
    }
    assert data["effective"] == data["defaults"]

    # 设置个人覆盖项
    r = client.put("/settings/me", headers=hb, json={
        "temperature": 0.2,
        "max_tokens": 512,
        "system_prompt": "你是猫娘助手",
        "auto_memory": False,
    })
    data = r.get_json()
    assert r.status_code == 200
    assert data["overrides"]["temperature"] == 0.2
    assert data["overrides"]["max_tokens"] == 512
    assert data["overrides"]["system_prompt"] == "你是猫娘助手"
    assert data["overrides"]["auto_memory"] is False
    assert data["effective"]["temperature"] == 0.2
    assert data["effective"]["max_tokens"] == 512
    assert data["effective"]["system_prompt"] == "你是猫娘助手"
    assert data["effective"]["auto_memory"] is False

    # 用户之间互不影响
    alice_data = client.get("/settings/me", headers=ha).get_json()
    assert alice_data["overrides"]["temperature"] is None
    assert resolve_effective_settings(alice_id)["temperature"] == data["defaults"]["temperature"]
    assert resolve_effective_settings(bob_id)["temperature"] == 0.2

    # 平台默认变化影响未覆盖项，但不影响已覆盖项
    storage.set_setting("temperature", "0.9")
    storage.set_setting("max_tokens", "1024")
    bob_eff = resolve_effective_settings(bob_id)
    assert bob_eff["temperature"] == 0.2 and bob_eff["max_tokens"] == 512
    alice_eff = resolve_effective_settings(alice_id)
    assert alice_eff["temperature"] == 0.9 and alice_eff["max_tokens"] == 1024

    # null / 空字符串清除对应覆盖项 → 回退平台默认
    r = client.put("/settings/me", headers=hb, json={"temperature": None, "system_prompt": "  "})
    data = r.get_json()
    assert data["overrides"]["temperature"] is None and data["effective"]["temperature"] == 0.9
    assert data["overrides"]["system_prompt"] is None and data["effective"]["system_prompt"] == ""

    # 恢复全部平台默认
    r = client.delete("/settings/me", headers=hb)
    data = r.get_json()
    assert r.status_code == 200
    assert all(v is None for v in data["overrides"].values())
    assert data["effective"] == data["defaults"]
    assert storage.get_user_settings(bob_id) == {}


def test_personal_settings_validation_is_atomic(client, register, login):
    _ha, hb = _admin_and_user(client, register, login)
    bob_id = storage.get_user_by_username("bob")["id"]

    assert client.get("/settings/me").status_code == 401

    # 一项合法一项非法 → 整体 400，合法项也不能落库
    r = client.put("/settings/me", headers=hb, json={"temperature": 0.3, "max_tokens": 99999})
    assert r.status_code == 400
    assert storage.get_user_settings(bob_id) == {}

    for bad in (
        {"temperature": 3},
        {"temperature": "hot"},
        {"temperature": True},
        {"max_tokens": 0},
        {"max_tokens": "many"},
        {"system_prompt": "x" * 4001},
        {"auto_memory": "yes"},
    ):
        r = client.put("/settings/me", headers=hb, json=bad)
        assert r.status_code == 400, (bad, r.status_code, r.get_json())

    # 请求体不是 JSON 对象
    assert client.put("/settings/me", headers=hb, json=["x"]).status_code == 400

    # 未知字段忽略，不影响其他字段
    r = client.put("/settings/me", headers=hb, json={"unknown": 1})
    assert r.status_code == 200
    assert r.get_json()["overrides"]["temperature"] is None


def test_chat_uses_personal_settings(client, register, login, monkeypatch):
    _ha, hb = _admin_and_user(client, register, login)
    alice_id = storage.get_user_by_username("alice")["id"]
    bob_id = storage.get_user_by_username("bob")["id"]

    storage.set_setting("temperature", "0.7")
    storage.set_setting("max_tokens", "2048")
    storage.set_setting("system_prompt", "GLOBAL-PERSONA")
    storage.set_setting("auto_memory", "1")

    client.put("/settings/me", headers=hb, json={
        "temperature": 0.15,
        "max_tokens": 333,
        "system_prompt": "PERSONAL-PERSONA",
        "auto_memory": False,
    })

    started = []

    class _FakeThread:
        def __init__(self, target=None, args=(), daemon=None, **kwargs):
            self.target, self.args = target, args

        def start(self):
            started.append(self.args)

    monkeypatch.setattr(cs_mod.threading, "Thread", _FakeThread)

    # bob：使用个人 temperature / max_tokens / 人设，且不触发自动记忆
    llm_bob = _FakeLLM("bob-reply")
    svc_bob = _make_service(llm_bob)
    conv_bob = storage.create_conversation(bob_id)
    svc_bob.chat(bob_id, "你好", session_id=conv_bob)
    assert llm_bob.bind_kwargs == {"temperature": 0.15, "max_tokens": 333}
    system_msgs = [m for m in llm_bob.messages if m.type == "system"]
    assert system_msgs and "PERSONAL-PERSONA" in system_msgs[0].content
    assert "GLOBAL-PERSONA" not in system_msgs[0].content
    assert started == []

    # alice：未设置个人偏好 → 使用平台默认，且触发自动记忆
    llm_alice = _FakeLLM("alice-reply")
    svc_alice = _make_service(llm_alice)
    conv_alice = storage.create_conversation(alice_id)
    svc_alice.chat(alice_id, "你好", session_id=conv_alice)
    assert llm_alice.bind_kwargs == {"temperature": 0.7, "max_tokens": 2048}
    system_msgs2 = [m for m in llm_alice.messages if m.type == "system"]
    assert system_msgs2 and "GLOBAL-PERSONA" in system_msgs2[0].content
    assert len(started) == 1


def test_global_config_allow_register_and_limits(client, register, login):
    ha, hb = _admin_and_user(client, register, login)

    cfg = client.get("/config", headers=ha).get_json()
    assert cfg["allow_register"] is True
    assert cfg["register_limit_per_hour"] == 5
    assert cfg["login_limit_per_15min"] == 20
    assert cfg["chat_limit_per_minute"] == 30
    assert client.get("/auth/config").get_json()["allow_register"] is True

    # 普通用户不能改平台配置
    assert client.put("/config", headers=hb, json={"allow_register": False}).status_code == 403

    # 管理员关闭注册：登录页配置变化 + 注册接口 403
    assert client.put("/config", headers=ha, json={"allow_register": False}).status_code == 200
    assert client.get("/auth/config").get_json()["allow_register"] is False
    r = client.post("/auth/register", json={"username": "carol", "password": "abc1234567"})
    assert r.status_code == 403

    # 重新开放后可以注册
    assert client.put("/config", headers=ha, json={"allow_register": True}).status_code == 200
    assert client.post("/auth/register", json={"username": "carol", "password": "abc1234567"}).status_code == 201

    # 限流配置校验（原子：非法项不落库）
    r = client.put("/config", headers=ha, json={"chat_limit_per_minute": 10, "register_limit_per_hour": 99999})
    assert r.status_code == 400
    cfg2 = client.get("/config", headers=ha).get_json()
    assert cfg2["chat_limit_per_minute"] == 30 and cfg2["register_limit_per_hour"] == 5
    assert client.put("/config", headers=ha, json={"chat_limit_per_minute": 10, "register_limit_per_hour": 0}).status_code == 200
    cfg3 = client.get("/config", headers=ha).get_json()
    assert cfg3["chat_limit_per_minute"] == 10 and cfg3["register_limit_per_hour"] == 0

    # 用户名格式校验
    r = client.post("/auth/register", json={"username": "ab", "password": "abc1234567"})
    assert r.status_code == 400
    r = client.post("/auth/register", json={"username": "bad name!", "password": "abc1234567"})
    assert r.status_code == 400
