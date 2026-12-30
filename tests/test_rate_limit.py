"""滑动窗口限流器单测 + 注册/登录/对话限流接口测试。"""

from internal.service import storage
from internal.service.rate_limit import SlidingWindowLimiter


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_sliding_window_limiter_unit():
    now = [0.0]
    lim = SlidingWindowLimiter(clock=lambda: now[0])

    assert lim.hit("k", 2, 10) == (True, 0)
    now[0] = 1.0
    assert lim.hit("k", 2, 10) == (True, 0)

    allowed, retry = lim.hit("k", 2, 10)
    assert allowed is False and retry == 9  # 首次命中在 0s，10s 窗口 → 还需 9s

    # 其他 key 不受影响
    assert lim.hit("other", 2, 10) == (True, 0)

    # 窗口滑过后恢复
    now[0] = 10.5
    assert lim.hit("k", 2, 10)[0] is True

    # limit <= 0 表示不限制
    for _ in range(100):
        assert lim.hit("unlimited", 0, 10) == (True, 0)

    lim.reset()
    assert lim.hit("k", 2, 10) == (True, 0)


def test_register_rate_limit_per_ip(client, register):
    storage.set_setting("register_limit_per_hour", "2")
    assert register("alice")["username"] == "alice"
    assert register("bob")["username"] == "bob"

    r = client.post("/auth/register", json={"username": "carol", "password": "abc1234567"})
    assert r.status_code == 429
    assert "error" in r.get_json()
    assert int(r.headers["Retry-After"]) > 0

    # 换一个 IP 不受影响
    r = client.post(
        "/auth/register",
        json={"username": "carol", "password": "abc1234567"},
        environ_base={"REMOTE_ADDR": "203.0.113.9"},
    )
    assert r.status_code == 201

    # 阈值设为 0 表示不限制
    storage.set_setting("register_limit_per_hour", "0")
    for name in ("dave", "erin", "frank"):
        assert register(name)["username"] == name


def test_login_rate_limit_per_ip_and_username(client, register):
    register("alice")
    storage.set_setting("login_limit_per_15min", "2")

    for _ in range(2):
        r = client.post("/auth/login", json={"username": "alice", "password": "wrong-pass-123"})
        assert r.status_code == 401

    # 达到上限后即使密码正确也返回 429
    r = client.post("/auth/login", json={"username": "alice", "password": "abc1234567"})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0

    # 另一个用户名不受影响
    register("bob")
    assert client.post("/auth/login", json={"username": "bob", "password": "abc1234567"}).status_code == 200


def test_chat_rate_limit_per_user(client, register, login):
    register("alice")   # admin
    register("bob")     # normal user
    register("carol")   # normal user
    ha = _auth(login("alice"))
    hb = _auth(login("bob"))
    hc = _auth(login("carol"))

    assert client.put("/config", headers=ha, json={"chat_limit_per_minute": 1}).status_code == 200

    # bob 未填 Key：第一次请求进入业务层返回 400；第二次被限流 429
    r = client.post("/chat", headers=hb, json={"message": "你好"})
    assert r.status_code == 400
    r = client.post("/chat", headers=hb, json={"message": "你好"})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) > 0

    # 流式接口与普通接口共用同一份额度
    r = client.post("/chat/stream", headers=hb, json={"message": "你好"})
    assert r.status_code == 429

    # 其他用户额度独立
    r = client.post("/chat", headers=hc, json={"message": "你好"})
    assert r.status_code == 400
