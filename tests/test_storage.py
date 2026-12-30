"""SQLite 存储测试：WAL、索引、列表分页（及旧数组返回兼容）。"""

from internal.service import storage

EXPECTED_INDEXES = {
    "idx_conversations_user",
    "idx_messages_conversation",
    "idx_memories_user",
    "idx_documents_user",
    "idx_audit_logs_user",
    "idx_audit_logs_created",
    "idx_audit_logs_deleted",
}


def test_wal_busy_timeout_and_indexes():
    with storage.db() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 5000
        indexes = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%'"
            ).fetchall()
        }
    assert EXPECTED_INDEXES <= indexes


def test_upsert_memory_returns_stable_id():
    first = storage.upsert_memory(1, "用户喜欢喝咖啡")
    assert isinstance(first, int) and first > 0
    # 同一用户同一内容重复写入：仍是同一条记录、同一个 id
    second = storage.upsert_memory(1, "用户喜欢喝咖啡")
    assert second == first
    assert storage.count_memories(1) == 1


def _auth_headers(token):
    return {"Authorization": f"Bearer {token}"}


def test_list_endpoints_optional_pagination(client, register, login):
    register("alice")
    headers = _auth_headers(login("alice"))

    # 会话：不传分页参数保持旧数组；传了返回 {items, total, limit, offset}
    conv_ids = [client.post("/conversations", headers=headers).get_json()["id"] for _ in range(5)]
    resp = client.get("/conversations", headers=headers)
    assert resp.status_code == 200 and isinstance(resp.get_json(), list)
    assert len(resp.get_json()) == 5

    resp = client.get("/conversations?limit=2&offset=0", headers=headers)
    data = resp.get_json()
    assert resp.status_code == 200
    assert data["total"] == 5 and data["limit"] == 2 and data["offset"] == 0
    assert [c["id"] for c in data["items"]] == [conv_ids[-1], conv_ids[-2]]

    resp = client.get("/conversations?limit=2&offset=4", headers=headers)
    data = resp.get_json()
    assert data["total"] == 5 and [c["id"] for c in data["items"]] == [conv_ids[0]]

    assert client.get("/conversations?limit=0", headers=headers).status_code == 400
    assert client.get("/conversations?offset=-1", headers=headers).status_code == 400
    assert client.get("/conversations?limit=abc", headers=headers).status_code == 400

    # 文档
    for i in range(3):
        r = client.post("/documents", headers=headers, json={"title": f"文档{i}", "content": f"文档内容 {i}"})
        assert r.status_code == 200
    all_docs = client.get("/documents", headers=headers).get_json()
    assert isinstance(all_docs, list) and len(all_docs) == 3
    page = client.get("/documents?limit=2&offset=1", headers=headers).get_json()
    assert page["total"] == 3 and len(page["items"]) == 2
    assert [d["title"] for d in page["items"]] == ["文档1", "文档0"]

    # 记忆
    for i in range(4):
        r = client.post("/memories", headers=headers, json={"content": f"记忆{i}"})
        assert r.status_code == 200
    all_mem = client.get("/memories", headers=headers).get_json()
    assert isinstance(all_mem, list) and len(all_mem) == 4
    page = client.get("/memories?limit=2&offset=0", headers=headers).get_json()
    assert page["total"] == 4 and len(page["items"]) == 2
    assert [m["content"] for m in page["items"]] == ["记忆3", "记忆2"]
