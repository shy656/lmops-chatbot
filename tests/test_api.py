"""接口与权限测试：静态资源、鉴权、配置权限、越权、上传、审计日志。"""

import io
from pathlib import Path

from internal.service import storage


def _headers(token):
    return {"Authorization": f"Bearer {token}"}


def _admin_and_user(client, register, login):
    register("alice")
    register("bob")
    return _headers(login("alice")), _headers(login("bob"))


def test_public_pages_and_auth_required(client):
    assert client.get("/ping").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/conversations").status_code == 401


def test_register_login_me(client, register, login):
    r = client.post("/auth/register", json={"username": "alice", "password": "abc1234567"})
    assert r.status_code == 201
    assert r.get_json()["username"] == "alice"

    # 第一个注册的用户自动成为管理员
    login_resp = client.post("/auth/login", json={"username": "alice", "password": "abc1234567"})
    assert login_resp.status_code == 200
    data = login_resp.get_json()
    assert data["role"] == "admin"

    me = client.get("/auth/me", headers=_headers(data["token"]))
    me_data = me.get_json()
    assert me.status_code == 200
    assert me_data["username"] == "alice" and me_data["role"] == "admin"
    assert isinstance(me_data["id"], int)

    # 第二个用户是普通角色
    register("bob")
    bob_token = login("bob")
    assert client.get("/auth/me", headers=_headers(bob_token)).get_json()["role"] == "user"


def test_config_admin_only_and_atomic_validation(client, register, login):
    admin, user = _admin_and_user(client, register, login)

    assert client.get("/config", headers=user).status_code == 403
    assert client.put("/config", headers=user, json={"temperature": 1.0}).status_code == 403

    cfg = client.get("/config", headers=admin)
    assert cfg.status_code == 200
    before_temp = cfg.get_json()["temperature"]
    assert "max_tokens" in cfg.get_json()

    # 一项合法、一项非法：整体 400，合法项也不能落库（原子校验）
    r = client.put("/config", headers=admin, json={"temperature": 0.5, "max_tokens": 99999})
    assert r.status_code == 400
    assert storage.get_setting("temperature") != "0.5"
    assert float(storage.get_setting("temperature")) == float(before_temp)

    # 合法更新生效
    r = client.put("/config", headers=admin, json={"temperature": 0.5, "max_tokens": 1024})
    assert r.status_code == 200
    cfg = client.get("/config", headers=admin).get_json()
    assert cfg["temperature"] == 0.5 and cfg["max_tokens"] == 1024


def test_conversation_idor(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    alice_id = storage.get_user_by_username("alice")["id"]

    conv_id = client.post("/conversations", headers=admin).get_json()["id"]
    storage.add_message(conv_id, "user", "alice 的私密消息")
    storage.add_message(conv_id, "assistant", "alice 的回复")

    assert client.get(f"/conversations/{conv_id}", headers=user).status_code == 404
    assert client.delete(f"/conversations/{conv_id}", headers=user).status_code == 404
    # 越权删除不能伤到原会话消息
    assert len(storage.get_messages(conv_id)) == 2

    # 用别人的 session_id 聊天（普通与流式）都要 404
    for path in ("/chat", "/chat/stream"):
        r = client.post(path, headers=user, json={"message": "hi", "session_id": conv_id})
        assert r.status_code == 404, (path, r.status_code, r.data[:100])

    # 本人可以正常读/删
    assert client.get(f"/conversations/{conv_id}", headers=admin).status_code == 200
    assert client.delete(f"/conversations/{conv_id}", headers=admin).status_code == 200
    assert storage.get_messages(conv_id) == []
    assert client.delete(f"/conversations/{conv_id}", headers=admin).status_code == 404
    assert storage.owns_conversation(conv_id, alice_id) is False


def test_upload_whitelist_uuid_and_cleanup(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    bob_id = storage.get_user_by_username("bob")["id"]

    # 非白名单扩展名
    r = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO(b"hello"), "evil.exe")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 400

    # 正常 txt 上传：落盘为 uploads/<user_id>/<uuid>.txt
    r = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO("公司年假 15 天".encode("utf-8")), "note.txt")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200, r.get_json()
    doc_id = r.get_json()["id"]
    doc = storage.get_document(doc_id, bob_id)
    path = Path(doc["file_path"])
    assert path.exists()
    assert path.parent.name == str(bob_id)
    assert path.name != "note.txt"

    # 别人读不到、删不掉
    assert client.get(f"/documents/{doc_id}", headers=admin).status_code == 404
    assert client.delete(f"/documents/{doc_id}", headers=admin).status_code == 404

    # 同名上传不互相覆盖
    r2 = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO(b"second"), "note.txt")},
        content_type="multipart/form-data",
    )
    doc2_id = r2.get_json()["id"]
    path2 = Path(storage.get_document(doc2_id, bob_id)["file_path"])
    assert path2.exists() and path2 != path

    # 删除文档同时清理物理文件
    assert client.delete(f"/documents/{doc_id}", headers=user).status_code == 200
    assert not path.exists()
    assert path2.exists()
    client.delete(f"/documents/{doc2_id}", headers=user)
    assert not path2.exists()

    # 超过 10MB 返回 413 且是 JSON
    r = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO(b"a" * (11 * 1024 * 1024)), "big.txt")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 413
    assert r.is_json and "error" in r.get_json()


def test_audit_logs_scoping_pagination_and_delete(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    alice_id = storage.get_user_by_username("alice")["id"]
    bob_id = storage.get_user_by_username("bob")["id"]

    for i in range(3):
        storage.add_audit_log(alice_id, None, f"a-in-{i}", "out", ["calculator"], 10, "success")
    for i in range(2):
        storage.add_audit_log(bob_id, None, f"b-in-{i}", "out", [], 5, "success")

    # 普通用户不能看全量、不能清理
    assert client.get("/audit-logs", headers=user).status_code == 403
    assert client.get("/audit-logs?user_id=1", headers=user).status_code == 403
    assert client.post("/audit-logs/cleanup", headers=user).status_code == 403

    # /audit-logs/me 只看自己，且支持分页
    r = client.get("/audit-logs/me", headers=user)
    data = r.get_json()
    assert r.status_code == 200
    assert data["total"] == 2 and len(data["items"]) == 2
    assert all(item["user_id"] == bob_id for item in data["items"])

    r = client.get("/audit-logs/me?limit=1&offset=1", headers=user)
    data = r.get_json()
    assert data["total"] == 2 and len(data["items"]) == 1

    # 管理员可筛选用户、可看全部
    r = client.get(f"/audit-logs?user_id={bob_id}", headers=admin)
    data = r.get_json()
    assert data["total"] == 2 and all(item["user_id"] == bob_id for item in data["items"])
    r = client.get("/audit-logs?limit=1&offset=0", headers=admin)
    assert r.get_json()["total"] == 5 and len(r.get_json()["items"]) == 1

    # 非法分页参数
    assert client.get("/audit-logs?limit=0", headers=admin).status_code == 400
    assert client.get("/audit-logs?offset=-1", headers=admin).status_code == 400
    assert client.get("/audit-logs?user_id=abc", headers=admin).status_code == 400

    # 用户软删自己的记录：自己列表消失，管理员仍可见并带标记
    bob_items = client.get("/audit-logs/me", headers=user).get_json()["items"]
    log_id = bob_items[0]["id"]

    r = client.delete(f"/audit-logs/{log_id}", headers=user)
    assert r.status_code == 200 and r.get_json()["deleted"] == "soft"
    assert storage.get_audit_log(log_id)["deleted_by_user"] == 1

    # 软删后本人列表少一条
    me_after = client.get("/audit-logs/me", headers=user).get_json()
    assert me_after["total"] == 1

    # 管理员仍能看到这条并带 deleted_by_user 标记
    admin_item = next(
        x for x in client.get("/audit-logs", headers=admin).get_json()["items"]
        if x["id"] == log_id
    )
    assert admin_item["deleted_by_user"] == 1

    # 管理员硬删：双方都看不到
    assert client.delete(f"/audit-logs/{log_id}", headers=admin).get_json()["deleted"] == "hard"
    assert storage.get_audit_log(log_id) is None
    assert client.delete("/audit-logs/999999", headers=admin).status_code == 404


def test_admin_users_guard(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    assert client.get("/admin/users", headers=user).status_code == 403
    users = client.get("/admin/users", headers=admin).get_json()
    assert {u["username"] for u in users} == {"alice", "bob"}

    alice_id = storage.get_user_by_username("alice")["id"]
    assert client.delete(f"/admin/users/{alice_id}", headers=admin).status_code == 400
