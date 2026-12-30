"""管理员数据备份与恢复。

备份包（zip）内容：
- manifest.json：格式版本、导出时间、各类数据条数
- llmops.db：SQLite 一致性快照（sqlite3 在线备份 API，包含 WAL 中尚未落盘的内容）
- uploads/：用户上传的原始文件
- chroma/：向量库目录（派生索引，尽力打包；缺失时恢复后检索会按需重建）

恢复流程：
1. 校验备份包（zip 结构、路径安全、数据库完整性、至少一个启用的管理员账号）
2. 先把当前数据另存为 storage/backups/pre-restore-*.zip（保留最近 5 份），恢复错了还能退回去
3. 替换数据库、上传目录与向量库目录
4. 重新执行 init_db()（兼容旧版本备份缺少的新列 / 默认配置），由调用方重置向量库客户端
"""

import json
import logging
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from internal.service import storage

logger = logging.getLogger(__name__)

BACKUP_FORMAT_VERSION = 1
KEEP_PRE_RESTORE = 5
# 备份包里必须存在的表（粗校验是不是本系统的数据库）
REQUIRED_TABLES = {"users", "conversations", "messages", "documents", "memories", "settings"}


class BackupError(ValueError):
    """备份包不合法或无法恢复（错误信息可直接展示给管理员）。"""


# ---------- 路径（都从 storage.DB_PATH 推导，测试里替换 DB_PATH 即整体隔离） ----------
def _db_path() -> Path:
    return Path(storage.DB_PATH)


def _storage_dir() -> Path:
    return _db_path().parent


def _uploads_dir() -> Path:
    from internal.service import loaders

    return Path(loaders.UPLOAD_DIR)


def _chroma_dir() -> Path:
    from internal.service import rag_service

    return Path(rag_service.CHROMA_DIR)


def _backup_dir() -> Path:
    d = _storage_dir() / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------- 导出 ----------
def _snapshot_db(dest: Path) -> None:
    """用 SQLite 在线备份 API 导出快照：比直接复制文件安全，也能带走 WAL 里的数据。"""
    src = sqlite3.connect(str(_db_path()), timeout=15)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _counts(conn) -> dict:
    counts = {}
    for table in ("users", "conversations", "messages", "documents", "memories"):
        try:
            counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except sqlite3.Error:
            counts[table] = None
    return counts


def _add_dir(zf: zipfile.ZipFile, src_dir: Path, arc_prefix: str) -> int:
    """把一个目录下的所有文件写进 zip（单个文件失败只记日志，不中断整体备份）。"""
    if not src_dir.exists():
        return 0
    added = 0
    for path in sorted(src_dir.rglob("*")):
        if not path.is_file():
            continue
        arcname = f"{arc_prefix}/{path.relative_to(src_dir).as_posix()}"
        try:
            zf.write(path, arcname)
            added += 1
        except OSError:
            logger.warning("备份时跳过无法读取的文件：%s", path)
    return added


def export_backup() -> Path:
    """把当前数据打包成 zip，返回文件路径（调用方用完后负责删除）。"""
    backup_root = _backup_dir()
    fd, zip_name = tempfile.mkstemp(prefix="export-", suffix=".zip", dir=str(backup_root))
    os.close(fd)
    zip_path = Path(zip_name)
    fd, snap_name = tempfile.mkstemp(prefix="snapshot-", suffix=".db", dir=str(backup_root))
    os.close(fd)
    snapshot_path = Path(snap_name)
    try:
        _snapshot_db(snapshot_path)
        conn = sqlite3.connect(str(snapshot_path))
        try:
            counts = _counts(conn)
        finally:
            conn.close()
        manifest = {
            "format": BACKUP_FORMAT_VERSION,
            "app": "llmops",
            "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "counts": counts,
        }
        files = 0
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            zf.write(snapshot_path, "llmops.db")
            files += 1
            files += _add_dir(zf, _uploads_dir(), "uploads")
            files += _add_dir(zf, _chroma_dir(), "chroma")
        logger.info("已导出备份 %s（%s 个文件，%s）", zip_path.name, files, counts)
        return zip_path
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    finally:
        snapshot_path.unlink(missing_ok=True)


# ---------- 校验 ----------
def _inspect_archive(zf: zipfile.ZipFile) -> dict:
    names = set(zf.namelist())
    if "manifest.json" not in names:
        raise BackupError("备份包缺少 manifest.json，可能不是本系统导出的备份")
    try:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    except Exception as e:
        raise BackupError("备份包的 manifest.json 已损坏，无法读取") from e
    if not isinstance(manifest, dict):
        raise BackupError("备份包的 manifest.json 格式不正确")
    try:
        fmt = int(manifest.get("format", 0))
    except (TypeError, ValueError):
        fmt = 0
    if fmt < 1:
        raise BackupError("备份包格式版本无法识别")
    if fmt > BACKUP_FORMAT_VERSION:
        raise BackupError("该备份包由更新版本的程序导出，当前版本无法恢复")
    if "llmops.db" not in names:
        raise BackupError("备份包缺少数据库文件 llmops.db")
    return manifest


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    """只解压普通文件，拒绝绝对路径 / .. 穿越（zip slip）。"""
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename
        parts = Path(name).parts
        if name.startswith("/") or name.startswith("\\") or ".." in parts or "\\" in name or ":" in name:
            raise BackupError("备份包内包含非法路径，已拒绝恢复")
        target = dest.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)


def _validate_db(db_file: Path) -> dict:
    """检查备份里的数据库：完整性、必需的表、至少一个启用的管理员。"""
    try:
        conn = sqlite3.connect(str(db_file))
    except sqlite3.DatabaseError as e:
        raise BackupError("备份中的数据库文件无法打开，可能已损坏") from e
    try:
        try:
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        except sqlite3.DatabaseError as e:
            raise BackupError("备份中的数据库文件无法打开，可能已损坏") from e
        if ok != "ok":
            raise BackupError("备份中的数据库已损坏（完整性检查未通过）")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = REQUIRED_TABLES - tables
        if missing:
            raise BackupError("备份中的数据库缺少必要的数据表：" + "、".join(sorted(missing)))
        try:
            admins = conn.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = 1"
            ).fetchone()[0]
        except sqlite3.DatabaseError as e:
            raise BackupError("备份中的数据库结构不完整（users 表缺少角色/启用状态字段）") from e
        if admins < 1:
            raise BackupError("备份中没有启用状态的管理员账号，恢复后将无法登录后台，已拒绝恢复")
        return _counts(conn)
    finally:
        conn.close()


# ---------- 恢复 ----------
def _prune_pre_restore() -> None:
    files = sorted(_backup_dir().glob("pre-restore-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[KEEP_PRE_RESTORE:]:
        old.unlink(missing_ok=True)


def _apply(new_db: Path, new_uploads: Path, new_chroma: Path) -> bool:
    """用备份内容替换当前数据；返回向量库目录是否恢复成功。"""
    db_path = _db_path()
    for suffix in ("-wal", "-shm"):
        side = Path(str(db_path) + suffix)
        if side.exists():
            side.unlink()
    os.replace(new_db, db_path)

    uploads = _uploads_dir()
    if uploads.exists():
        shutil.rmtree(uploads)
    if new_uploads.exists():
        shutil.copytree(new_uploads, uploads)
    else:
        uploads.mkdir(parents=True, exist_ok=True)

    chroma = _chroma_dir()
    chroma_ok = True
    try:
        if chroma.exists():
            shutil.rmtree(chroma)
        if new_chroma.exists():
            shutil.copytree(new_chroma, chroma)
    except OSError:
        # 例如 Windows 下旧向量库文件仍被占用：不阻断恢复，只是向量库维持现状
        chroma_ok = False
        logger.exception("恢复向量库目录失败，已保留当前向量库")
    return chroma_ok


def restore_backup(zip_path: Path) -> dict:
    """校验并恢复备份，返回恢复结果摘要；不合法时抛 BackupError。"""
    if not zipfile.is_zipfile(zip_path):
        raise BackupError("不是有效的 zip 备份包")
    with zipfile.ZipFile(zip_path) as zf:
        manifest = _inspect_archive(zf)

    work_dir = Path(tempfile.mkdtemp(prefix="restore-", dir=str(_backup_dir())))
    try:
        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract(zf, work_dir)
        new_db = work_dir / "llmops.db"
        if not new_db.is_file():
            raise BackupError("备份包里的数据库文件缺失")
        counts = _validate_db(new_db)
        new_uploads = work_dir / "uploads"
        new_chroma = work_dir / "chroma"

        # 恢复前先把当前状态另存一份
        pre_restore_name = None
        try:
            safety = export_backup()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            kept = _backup_dir() / f"pre-restore-{stamp}.zip"
            os.replace(safety, kept)
            pre_restore_name = kept.name
            _prune_pre_restore()
        except Exception:
            logger.exception("恢复前自动备份失败，仍继续执行恢复")

        chroma_ok = _apply(new_db, new_uploads, new_chroma)
        # 旧版本备份可能缺少后加的列 / 默认配置，借 init_db 的幂等迁移补齐
        storage.init_db()

        result = {
            "format": manifest.get("format"),
            "exported_at": manifest.get("exported_at"),
            "counts": counts,
            "pre_restore_backup": pre_restore_name,
            "chroma_restored": chroma_ok and new_chroma.exists(),
        }
        logger.info("备份恢复完成：%s", result)
        return result
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def restore_backup_stream(stream) -> dict:
    """把上传的备份流落盘后恢复（校验失败抛 BackupError）。"""
    fd, tmp_name = tempfile.mkstemp(prefix="upload-", suffix=".zip", dir=str(_backup_dir()))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with open(tmp_path, "wb") as out:
            shutil.copyfileobj(stream, out)
        return restore_backup(tmp_path)
    finally:
        tmp_path.unlink(missing_ok=True)
