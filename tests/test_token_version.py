"""token_version 测试：改密 / 管理员重置密码后，旧 token 立即失效。"""

from internal.service import storage


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_change_password_invalidates_old_token_and_returns_new_one(client, register, login):
    register("alice")
    old_token = login("alice")
    headers = _auth(old_token)

    r = client.put(
        "/auth/password",
        headers=headers,
        json={"old_password": "abc1234567", "new_password": "NewPass12345"},
    )
    assert r.status_code == 200, r.get_json()
    new_token = r.get_json().get("token")
    assert new_token and new_token != old_token

    # 旧 token 立刻失效，新 token 可继续用
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.get("/auth/me", headers=_auth(new_token)).status_code == 200

    # 旧密码不能再登录，新密码可以
    assert client.post("/auth/login", json={"username": "alice", "password": "abc1234567"}).status_code == 401
    assert client.post("/auth/login", json={"username": "alice", "password": "NewPass12345"}).status_code == 200

    # 数据库里的 token_version 已递增
    assert storage.get_user_by_username("alice")["token_version"] == 1


def test_change_password_wrong_old_password_keeps_token(client, register, login):
    register("alice")
    token = login("alice")
    headers = _auth(token)

    r = client.put(
        "/auth/password", headers=headers,
        json={"old_password": "wrong-password-1", "new_password": "NewPass12345"},
    )
    assert r.status_code == 400
    # 原密码错误不应让当前 token 失效
    assert client.get("/auth/me", headers=headers).status_code == 200


def test_admin_reset_password_invalidates_target_tokens(client, register, login):
    register("alice")
    register("bob")
    admin = _auth(login("alice"))
    bob_token = login("bob")
    bob_headers = _auth(bob_token)

    bob_id = storage.get_user_by_username("bob")["id"]
    r = client.put(f"/admin/users/{bob_id}", headers=admin, json={"password": "ResetPass12345"})
    assert r.status_code == 200, r.get_json()

    # 被重置用户的旧 token 失效，管理员自己不受影响
    assert client.get("/auth/me", headers=bob_headers).status_code == 401
    assert client.get("/auth/me", headers=admin).status_code == 200
    assert client.post("/auth/login", json={"username": "bob", "password": "ResetPass12345"}).status_code == 200
