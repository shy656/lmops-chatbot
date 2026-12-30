"""文档与上传配额测试：文档数、单文件大小、单文档字符上限与配置校验。"""

import io

from internal.handler import data_handler as data_handler_module
from internal.service import storage


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _admin_and_user(client, register, login):
    register("alice")
    register("bob")
    return _auth(login("alice")), _auth(login("bob"))


def test_document_count_and_char_quotas(client, register, login):
    admin, user = _admin_and_user(client, register, login)

    r = client.put("/config", headers=admin, json={"max_documents_per_user": 1, "max_document_chars": 20})
    assert r.status_code == 200
    cfg = client.get("/config", headers=admin).get_json()
    assert cfg["max_documents_per_user"] == 1
    assert cfg["max_document_chars"] == 20
    assert "max_upload_mb" in cfg

    # 第一篇成功
    r = client.post("/documents", headers=user, json={"title": "d1", "content": "短内容"})
    assert r.status_code == 200
    doc_id = r.get_json()["id"]

    # 超出文档数上限
    r = client.post("/documents", headers=user, json={"title": "d2", "content": "第二篇"})
    assert r.status_code == 403
    assert "上限" in r.get_json()["error"]

    # 更新时单文档字符超限
    r = client.put(f"/documents/{doc_id}", headers=user, json={"title": "d1", "content": "字" * 21})
    assert r.status_code == 400
    assert "上限" in r.get_json()["error"]

    # 删除后可再新增；新增超长被拒
    assert client.delete(f"/documents/{doc_id}", headers=user).status_code == 200
    r = client.post("/documents", headers=user, json={"title": "long", "content": "字" * 21})
    assert r.status_code == 400
    r = client.post("/documents", headers=user, json={"title": "d2", "content": "短"})
    assert r.status_code == 200


def test_zero_quota_means_unlimited(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    assert client.put(
        "/config", headers=admin,
        json={"max_documents_per_user": 0, "max_document_chars": 0},
    ).status_code == 200
    for i in range(5):
        r = client.post("/documents", headers=user, json={"title": f"d{i}", "content": "x" * 500})
        assert r.status_code == 200
    assert storage.count_documents(storage.get_user_by_username("bob")["id"]) == 5


def test_upload_size_limit_quota_and_cleanup(client, register, login):
    admin, user = _admin_and_user(client, register, login)
    bob_id = storage.get_user_by_username("bob")["id"]

    # 上传上限设为 1MB；取消字符上限方便单独验证大小限制
    assert client.put(
        "/config", headers=admin, json={"max_upload_mb": 1, "max_document_chars": 0}
    ).status_code == 200

    big = io.BytesIO(b"a" * (1024 * 1024 + 10))
    r = client.post(
        "/documents/upload", headers=user,
        data={"file": (big, "big.txt")}, content_type="multipart/form-data",
    )
    assert r.status_code == 413
    assert r.is_json and "1MB" in r.get_json()["error"]

    # 超限文件不应留在上传目录
    upload_dir = data_handler_module.UPLOAD_DIR / str(bob_id)
    assert not upload_dir.exists() or not any(upload_dir.iterdir())
    assert storage.count_documents(bob_id) == 0

    # 调高到 2MB 后可上传
    assert client.put("/config", headers=admin, json={"max_upload_mb": 2}).status_code == 200
    ok = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO(b"a" * (1024 * 1024 + 10)), "ok.txt")},
        content_type="multipart/form-data",
    )
    assert ok.status_code == 200, ok.get_json()
    ok_id = ok.get_json()["id"]

    # 单文档字符上限：解析后超长 → 400 且清理文件
    assert client.put(
        "/config", headers=admin, json={"max_document_chars": 5}
    ).status_code == 200
    r = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO(b"123456"), "long.txt")}, content_type="multipart/form-data",
    )
    assert r.status_code == 400 and "上限" in r.get_json()["error"]
    files = list(upload_dir.iterdir())
    assert len(files) == 1  # 只剩第一次成功上传的文件

    # 文档数配额在上传接口同样生效（先删掉已有文档）
    assert client.delete(f"/documents/{ok_id}", headers=user).status_code == 200
    assert list(upload_dir.iterdir()) == []

    assert client.put(
        "/config", headers=admin,
        json={"max_document_chars": 0, "max_documents_per_user": 1, "max_upload_mb": 2},
    ).status_code == 200
    first = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO(b"hello"), "a.txt")}, content_type="multipart/form-data",
    )
    assert first.status_code == 200
    second = client.post(
        "/documents/upload", headers=user,
        data={"file": (io.BytesIO(b"hello2"), "b.txt")}, content_type="multipart/form-data",
    )
    assert second.status_code == 403 and "上限" in second.get_json()["error"]
    assert len(list(upload_dir.iterdir())) == 1


def test_quota_config_validation_is_atomic(client, register, login):
    admin, _ = _admin_and_user(client, register, login)

    # 一项合法、一项非法：整体 400，合法项不落库
    r = client.put("/config", headers=admin, json={"temperature": 0.2, "max_upload_mb": 0})
    assert r.status_code == 400
    assert storage.get_setting("temperature") != "0.2"

    for body in (
        {"max_upload_mb": 0},
        {"max_upload_mb": 101},
        {"max_documents_per_user": -1},
        {"max_documents_per_user": 100001},
        {"max_document_chars": -1},
        {"max_document_chars": 5000001},
    ):
        r = client.put("/config", headers=admin, json=body)
        assert r.status_code == 400, body

    # 普通用户不能修改配额
    user = _auth(login("bob"))
    assert client.put("/config", headers=user, json={"max_documents_per_user": 999}).status_code == 403
