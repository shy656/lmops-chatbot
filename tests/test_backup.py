"""管理员数据备份与恢复测试：导出内容、权限守卫、恢复往返与非法备份包。"""

import io
import json
import sqlite3
import zipfile

from internal.service import loaders, storage
from internal.service import rag_service as rag_module


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _admin_and_user(client, register, login):
    register("alice")
    register("bob")
    return _auth(login("alice")), _auth(login("bob"))


def _dirs():
    return loaders.UPLOAD_DIR, rag_module.CHROMA_DIR, storage.DB_PATH.parent / "backups"


def _make_backup(client, admin_headers):
    r = client.get("/admin/backup", headers=admin_headers)
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("application/zip")
    assert "attachment" in r.headers.get("Content-Disposition", "")
    data = r.data
    r.close()  # 模拟服务器响应发送完毕（触发临时文件清理）
    return data


def test_export_backup_contains_manifest_db_and_dirs(client, register, login):
    admin, _user = _admin_and_user(client, register, login)
    alice_id = storage.get_user_by_username("alice")["id"]
    storage.create_conversation(alice_id, "测试会话")
    upload_dir, chroma_dir, backup_dir = _dirs()
    (upload_dir / str(alice_id)).mkdir(parents=True, exist_ok=True)
    (upload_dir / str(alice_id) / "note.txt").write_text("上传内容", encoding="utf-8")
    (chroma_dir / "index").mkdir(parents=True, exist_ok=True)
    (chroma_dir / "index" / "fake.bin").write_bytes(b"\x00\x01\x02")

    raw = _make_backup(client, admin)

    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["format"] == 1
        assert manifest["counts"]["users"] == 2
        assert manifest["counts"]["conversations"] == 1
        assert "llmops.db" in names
        assert f"uploads/{alice_id}/note.txt" in names
        assert "chroma/index/fake.bin" in names
        # 数据库快照是可用的 SQLite 文件
        db_bytes = zf.read("llmops.db")
    tmp_db = backup_dir / "check.db"
    tmp_db.write_bytes(db_bytes)
    conn = sqlite3.connect(str(tmp_db))
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
    finally:
        conn.close()
    tmp_db.unlink(missing_ok=True)

    # 导出用的临时文件已清理
    assert not list(backup_dir.glob("export-*.zip"))


def test_backup_endpoints_require_admin(client, register, login):
    _admin, user = _admin_and_user(client, register, login)
    assert client.get("/admin/backup").status_code == 401
    assert client.get("/admin/backup", headers=user).status_code == 403
    assert client.post(
        "/admin/backup/restore", headers=user,
        data={"file": (io.BytesIO(b"not a zip"), "x.zip")},
        content_type="multipart/form-data",
    ).status_code == 403
    assert client.post("/admin/backup/restore", headers=user).status_code == 403


def test_restore_roundtrip_replaces_data_and_keeps_pre_restore_copy(client, register, login):
    admin, _user = _admin_and_user(client, register, login)
    alice_id = storage.get_user_by_username("alice")["id"]
    storage.add_document(alice_id, "旧文档", "旧内容")
    upload_dir, chroma_dir, backup_dir = _dirs()
    (upload_dir / str(alice_id)).mkdir(parents=True, exist_ok=True)
    (upload_dir / str(alice_id) / "old.txt").write_text("old", encoding="utf-8")
    (chroma_dir / "index").mkdir(parents=True, exist_ok=True)
    (chroma_dir / "index" / "old.bin").write_bytes(b"old")

    backup_bytes = _make_backup(client, admin)

    # 备份后继续修改数据：新增文档/文件/用户，删掉旧上传文件
    storage.add_document(alice_id, "新文档", "新内容")
    (upload_dir / str(alice_id) / "old.txt").unlink()
    (upload_dir / str(alice_id) / "new.txt").write_text("new", encoding="utf-8")
    (chroma_dir / "index" / "new.bin").write_bytes(b"new")
    register("carol")

    # 恢复备份
    r = client.post(
        "/admin/backup/restore",
        headers=admin,
        data={"file": (io.BytesIO(backup_bytes), "backup.zip")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["ok"] is True
    assert body["counts"]["users"] == 2
    assert body["counts"]["documents"] == 1

    # 数据回到备份时的状态
    assert storage.get_user_by_username("carol") is None
    docs = storage.list_documents(alice_id)
    assert [d["title"] for d in docs] == ["旧文档"]
    assert (upload_dir / str(alice_id) / "old.txt").exists()
    assert not (upload_dir / str(alice_id) / "new.txt").exists()
    assert (chroma_dir / "index" / "old.bin").exists()
    assert not (chroma_dir / "index" / "new.bin").exists()

    # 恢复前自动留了一份当前数据的备份（找回误恢复前的状态）
    pre = body["pre_restore_backup"]
    assert pre and pre.startswith("pre-restore-")
    pre_path = backup_dir / pre
    assert pre_path.exists()
    with zipfile.ZipFile(pre_path) as zf:
        assert "llmops.db" in zf.namelist()


def _zip_with(files: dict[str, bytes]) -> io.BytesIO:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    buf.seek(0)
    return buf


def _post_restore(client, admin, buf, filename="backup.zip"):
    return client.post(
        "/admin/backup/restore",
        headers=admin,
        data={"file": (buf, filename)},
        content_type="multipart/form-data",
    )


def test_restore_rejects_bad_upload(client, register, login):
    admin, _user = _admin_and_user(client, register, login)

    # 没带文件
    assert client.post("/admin/backup/restore", headers=admin).status_code == 400

    # 不是 zip
    r = _post_restore(client, admin, io.BytesIO(b"hello world"), "x.zip")
    assert r.status_code == 400 and "zip" in r.get_json()["error"].lower()

    # zip 但缺 manifest
    r = _post_restore(client, admin, _zip_with({"llmops.db": b"x"}))
    assert r.status_code == 400 and "manifest" in r.get_json()["error"]

    # 备份包路径穿越
    r = _post_restore(client, admin, _zip_with({
        "manifest.json": json.dumps({"format": 1}).encode(),
        "llmops.db": b"x",
        "../evil.txt": b"oops",
    }))
    assert r.status_code == 400 and "非法路径" in r.get_json()["error"]

    # 来自更新版本的备份
    r = _post_restore(client, admin, _zip_with({
        "manifest.json": json.dumps({"format": 99}).encode(),
        "llmops.db": b"x",
    }))
    assert r.status_code == 400 and "无法恢复" in r.get_json()["error"]

    # 数据未被破坏
    assert storage.get_user_by_username("alice") is not None


def _db_without_admins_bytes() -> bytes:
    """复制当前测试库并把所有管理员降级，得到一个"没有启用管理员"的数据库。"""
    tmp = storage.DB_PATH.parent / "no_admin.db"
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(str(storage.DB_PATH))
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
            dst.execute("UPDATE users SET role = 'user'")
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()
    data = tmp.read_bytes()
    tmp.unlink(missing_ok=True)
    return data


def test_restore_rejects_backup_without_active_admin(client, register, login):
    admin, _user = _admin_and_user(client, register, login)
    buf = _zip_with({
        "manifest.json": json.dumps({"format": 1, "counts": {}}).encode(),
        "llmops.db": _db_without_admins_bytes(),
    })
    r = _post_restore(client, admin, buf)
    assert r.status_code == 400 and "管理员" in r.get_json()["error"]

    # 当前数据未被覆盖
    assert storage.get_user_by_username("alice") is not None
    assert storage.get_user_by_username("bob") is not None
