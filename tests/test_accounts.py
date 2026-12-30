"""账号管理测试：创建/禁用/角色/重置密码/自助改密/级联删除与权限守卫。"""

import io
from pathlib import Path

from internal.service import storage


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _admin_and_user(client, register, login):
    register("alice")
    register("bob")
    return _auth(login("alice")), _auth(login("bob"))


def test_admin_user_list_and_create(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    bob_id = storage.get_user_by_username("bob")["id"]

    # 普通用户无权访问任何用户管理接口
    assert client.get("/admin/users", headers=user).status_code == 403
    assert client.post(
        "/admin/users", headers=user,
        json={"username": "carol", "password": "CarolPass123"},
    ).status_code == 403
    assert client.put(f"/admin/users/{bob_id}", headers=user, json={"is_active": False}).status_code == 403
    assert client.delete(f"/admin/users/{bob_id}", headers=user).status_code == 403

    users = client.get("/admin/users", headers=admin).get_json()
    assert {u["username"] for u in users} == {"alice", "bob"}
    alice = next(u for u in users if u["username"] == "alice")
    bob = next(u for u in users if u["username"] == "bob")
    assert alice["role"] == "admin" and alice["is_active"] == 1
    for key in ("is_active", "created_at", "conversation_count", "document_count", "memory_count"):
        assert key in bob

    # 管理员直接创建普通用户，不受注册开关限制
    storage.set_setting("allow_register", "0")
    r = client.post(
        "/admin/users", headers=admin,
        json={"username": "carol", "password": "CarolPass123", "role": "user"},
    )
    assert r.status_code == 201, r.get_json()
    assert client.post("/auth/login", json={"username": "carol", "password": "CarolPass123"}).status_code == 200

    # 重复用户名 / 弱密码 / 非法角色
    assert client.post(
        "/admin/users", headers=admin,
        json={"username": "carol", "password": "CarolPass123"},
    ).status_code == 400
    assert client.post(
        "/admin/users", headers=admin,
        json={"username": "dave", "password": "short"},
    ).status_code == 400
    assert client.post(
        "/admin/users", headers=admin,
        json={"username": "dave", "password": "DavePass1234", "role": "root"},
    ).status_code == 400

    # 可以创建管理员
    r = client.post(
        "/admin/users", headers=admin,
        json={"username": "eve", "password": "EvePass12345", "role": "admin"},
    )
    assert r.status_code == 201
    eve_token = client.post("/auth/login", json={"username": "eve", "password": "EvePass12345"}).get_json()["token"]
    assert client.get("/admin/users", headers=_auth(eve_token)).status_code == 200


def test_disable_user_blocks_token_and_login_then_reenable(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    bob_id = storage.get_user_by_username("bob")["id"]

    assert client.get("/auth/me", headers=user).status_code == 200

    r = client.put(f"/admin/users/{bob_id}", headers=admin, json={"is_active": False})
    assert r.status_code == 200
    assert r.get_json()["user"]["is_active"] is False

    # 已签发的 token 立即失效
    r = client.get("/auth/me", headers=user)
    assert r.status_code == 401 and "禁用" in r.get_json()["error"]
    assert client.get("/conversations", headers=user).status_code == 401

    # 登录也被拒绝
    r = client.post("/auth/login", json={"username": "bob", "password": "abc1234567"})
    assert r.status_code == 401 and "禁用" in r.get_json()["error"]

    # 重新启用后旧 token 不会复活（禁用时 token_version 已递增），必须重新登录
    assert client.put(f"/admin/users/{bob_id}", headers=admin, json={"is_active": True}).status_code == 200
    assert client.get("/auth/me", headers=user).status_code == 401
    assert client.post("/auth/login", json={"username": "bob", "password": "abc1234567"}).status_code == 200


def test_role_change_and_self_protection(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    alice_id = storage.get_user_by_username("alice")["id"]
    bob_id = storage.get_user_by_username("bob")["id"]

    # 提升 bob 为管理员 → 可访问管理员接口；降回普通用户 → 403
    assert client.put(f"/admin/users/{bob_id}", headers=admin, json={"role": "admin"}).status_code == 200
    assert client.get("/admin/users", headers=user).status_code == 200
    assert client.put(f"/admin/users/{bob_id}", headers=admin, json={"role": "user"}).status_code == 200
    assert client.get("/admin/users", headers=user).status_code == 403

    # 管理员不能禁用/降级/删除自己
    assert client.put(f"/admin/users/{alice_id}", headers=admin, json={"is_active": False}).status_code == 400
    assert client.put(f"/admin/users/{alice_id}", headers=admin, json={"role": "user"}).status_code == 400
    assert client.delete(f"/admin/users/{alice_id}", headers=admin).status_code == 400

    # 非法参数与不存在的用户
    assert client.put(f"/admin/users/{bob_id}", headers=admin, json={"is_active": "no"}).status_code == 400
    assert client.put(f"/admin/users/{bob_id}", headers=admin, json={"role": "root"}).status_code == 400
    assert client.put("/admin/users/999999", headers=admin, json={"is_active": False}).status_code == 404
    assert client.delete("/admin/users/999999", headers=admin).status_code == 404


def test_admin_reset_password_and_self_change_password(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    bob_id = storage.get_user_by_username("bob")["id"]

    # 管理员重置 bob 密码
    assert client.put(
        f"/admin/users/{bob_id}", headers=admin, json={"password": "ResetPass12345"}
    ).status_code == 200
    assert client.post("/auth/login", json={"username": "bob", "password": "abc1234567"}).status_code == 401
    new_token = client.post(
        "/auth/login", json={"username": "bob", "password": "ResetPass12345"}
    ).get_json()["token"]
    hb = _auth(new_token)

    # 自助修改：原密码错误 / 新密码太弱 → 400
    assert client.put(
        "/auth/password", headers=hb,
        json={"old_password": "wrong-password", "new_password": "AnotherPass123"},
    ).status_code == 400
    assert client.put(
        "/auth/password", headers=hb,
        json={"old_password": "ResetPass12345", "new_password": "short"},
    ).status_code == 400

    # 正常修改成功：旧密码失效、新密码可登录
    r = client.put(
        "/auth/password", headers=hb,
        json={"old_password": "ResetPass12345", "new_password": "AnotherPass123"},
    )
    assert r.status_code == 200
    assert client.post("/auth/login", json={"username": "bob", "password": "ResetPass12345"}).status_code == 401
    assert client.post("/auth/login", json={"username": "bob", "password": "AnotherPass123"}).status_code == 200


def test_delete_user_cascades_data_files_and_vectors(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    bob_id = storage.get_user_by_username("bob")["id"]

    conv_id = client.post("/conversations", headers=user).get_json()["id"]
    storage.add_message(conv_id, "user", "hello")
    storage.add_message(conv_id, "assistant", "hi")
    storage.upsert_memory(bob_id, "喜欢篮球")
    storage.add_audit_log(bob_id, conv_id, "in", "out", ["calculator"], 10, "success")
    storage.add_token_usage(bob_id, conv_id, "chat", "deepseek-chat", 10, 10, 0, 20, 0.001)
    assert client.put(
        "/api-keys/deepseek", headers=user,
        json={"api_key": "sk-test-1234567890abcdefghijklmn"},
    ).status_code == 200
    assert client.put("/settings/me", headers=user, json={"temperature": 0.3}).status_code == 200

    uploaded = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO(b"hello world"), "note.txt")}, content_type="multipart/form-data",
    )
    assert uploaded.status_code == 200
    doc_path = Path(storage.get_document(uploaded.get_json()["id"], bob_id)["file_path"])
    assert doc_path.exists()

    # 管理员删除用户
    r = client.delete(f"/admin/users/{bob_id}", headers=admin)
    assert r.status_code == 200 and r.get_json()["ok"] is True

    assert storage.get_user_by_id(bob_id) is None
    with storage.db() as conn:
        for table in (
            "conversations", "memories", "documents", "audit_logs",
            "token_usage", "user_api_keys", "user_settings",
        ):
            n = conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ?", (bob_id,)).fetchone()["n"]
            assert n == 0, table
        assert conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"] == 0

    # 上传文件已清理，旧 token 立即失效
    assert not doc_path.exists()
    assert client.get("/auth/me", headers=user).status_code == 401
