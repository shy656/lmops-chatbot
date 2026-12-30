"""SQLite 持久化：会话、消息、记忆、知识库、插件开关、设置、用户（多用户按 user_id 隔离）。"""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[2] / "storage" / "llmops.db"


@contextmanager
def db():
    # timeout + busy_timeout：后台记忆线程与请求并发写时先等锁，而不是直接报 database is locked
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    """建表、迁移、写入默认数据。应用启动时调用一次。"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        # WAL：读写并发不互斥（日志库放这里设置一次即持久生效）
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT DEFAULT '新对话',
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                updated_at TEXT DEFAULT (datetime('now', 'localtime')),
                UNIQUE(user_id, content)
            );
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS plugins (
                name TEXT PRIMARY KEY,
                enabled INTEGER DEFAULT 1,
                config TEXT DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                is_active INTEGER NOT NULL DEFAULT 1,
                token_version INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                session_id INTEGER,
                user_input TEXT,
                final_output TEXT,
                tool_calls TEXT DEFAULT '[]',
                latency_ms INTEGER,
                status TEXT,
                deleted_by_user INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS token_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                session_id INTEGER,
                kind TEXT NOT NULL DEFAULT 'chat',
                model TEXT,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                cost REAL NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE TABLE IF NOT EXISTS user_api_keys (
                user_id INTEGER NOT NULL,
                provider TEXT NOT NULL,
                key_ciphertext TEXT NOT NULL,
                key_hint TEXT,
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                updated_at TEXT DEFAULT (datetime('now', 'localtime')),
                PRIMARY KEY (user_id, provider)
            );
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER PRIMARY KEY,
                temperature REAL,
                max_tokens INTEGER,
                system_prompt TEXT,
                auto_memory INTEGER,
                updated_at TEXT DEFAULT (datetime('now', 'localtime'))
            );
            CREATE INDEX IF NOT EXISTS idx_token_usage_user ON token_usage(user_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_token_usage_created ON token_usage(created_at);
            CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);
            CREATE INDEX IF NOT EXISTS idx_memories_user ON memories(user_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_documents_user ON documents(user_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_audit_logs_user ON audit_logs(user_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at);
            CREATE INDEX IF NOT EXISTS idx_audit_logs_deleted ON audit_logs(deleted_by_user);
            """
        )
        _migrate_memories(conn)
        _migrate_plugins(conn)
        _migrate_user_id(conn)
        _migrate_document_file_path(conn)
        _migrate_audit_deleted_by_user(conn)
        _migrate_users_is_active(conn)
        _migrate_users_token_version(conn)
        conn.executemany(
            "INSERT OR IGNORE INTO plugins (name, enabled, config) VALUES (?, 1, '{}')",
            [("get_current_time",), ("calculator",), ("random_number",),
             ("day_of_week",), ("base64_codec",), ("random_password",),
             ("web_search",), ("weather",)],
        )
        from config.settings import Settings

        _settings = Settings()
        conn.executemany(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            [
                ("auto_memory", "1"),
                ("temperature", "0.7"),
                ("max_tokens", str(_settings.deepseek_max_tokens)),
                ("audit_retention_days", "30"),
                ("audit_max_rows", "5000"),
                ("allow_register", "1" if _settings.allow_register else "0"),
                ("register_limit_per_hour", str(_settings.register_limit_per_hour)),
                ("login_limit_per_15min", str(_settings.login_limit_per_15min)),
                ("chat_limit_per_minute", str(_settings.chat_limit_per_minute)),
                ("max_documents_per_user", str(_settings.max_documents_per_user)),
                ("max_upload_mb", str(_settings.max_upload_mb)),
                ("max_document_chars", str(_settings.max_document_chars)),
            ],
        )


def _migrate_memories(conn):
    """旧版 memories 表没有 updated_at / user_id，重建并保留数据。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()]
    if "updated_at" in cols and "user_id" in cols:
        return
    conn.execute("DROP TABLE IF EXISTS memories")
    conn.execute(
        """
        CREATE TABLE memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT DEFAULT (datetime('now', 'localtime')),
            UNIQUE(user_id, content)
        )
        """
    )


def _migrate_plugins(conn):
    """旧版 plugins 表没有 config 列，补上。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(plugins)").fetchall()]
    if "config" in cols:
        return
    conn.execute("ALTER TABLE plugins ADD COLUMN config TEXT DEFAULT '{}'")


def _migrate_document_file_path(conn):
    """documents 表补 file_path 列：记录上传文件的落盘路径，删除文档时清理。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()]
    if "file_path" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN file_path TEXT")


def _migrate_audit_deleted_by_user(conn):
    """audit_logs 表补 deleted_by_user 列：用户软删除标记（管理员仍可见），默认 0。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(audit_logs)").fetchall()]
    if "deleted_by_user" not in cols:
        conn.execute("ALTER TABLE audit_logs ADD COLUMN deleted_by_user INTEGER NOT NULL DEFAULT 0")


def _migrate_users_is_active(conn):
    """users 表补 is_active 列：管理员可禁用账号，1 启用 / 0 禁用。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "is_active" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")


def _migrate_users_token_version(conn):
    """users 表补 token_version 列：每次改密/重置/重置会话时 +1，旧 JWT 里的 tv 不匹配即失效。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "token_version" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0")


def _migrate_user_id(conn):
    """旧版 conversations / documents 没有 user_id，补上（旧数据归到 user 1）。"""
    for table in ("conversations", "documents"):
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        if "user_id" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1")
    ucols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "role" not in ucols:
        conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")


# ---------- 会话 ----------
def create_conversation(user_id, title="新对话"):
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO conversations (user_id, title) VALUES (?, ?)", (user_id, title)
        )
        return cur.lastrowid


def list_conversations(user_id, limit=None, offset=0):
    """会话列表（按 id 倒序）。limit 为 None 时返回全部，否则分页。"""
    sql = """SELECT c.id, c.title, c.created_at,
                    (SELECT content FROM messages WHERE conversation_id = c.id
                     ORDER BY id DESC LIMIT 1) AS last_message
             FROM conversations c WHERE c.user_id = ? ORDER BY c.id DESC"""
    params: list = [user_id]
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params += [int(limit), int(offset)]
    with db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def count_conversations(user_id):
    with db() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM conversations WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]


def get_conversation(conv_id, user_id):
    with db() as conn:
        conv = conn.execute(
            "SELECT * FROM conversations WHERE id = ? AND user_id = ?", (conv_id, user_id)
        ).fetchone()
        if not conv:
            return None
        msgs = conn.execute(
            "SELECT id, role, content FROM messages WHERE conversation_id = ? ORDER BY id", (conv_id,)
        ).fetchall()
    return {"id": conv["id"], "title": conv["title"], "messages": [dict(m) for m in msgs]}


def owns_conversation(conv_id, user_id):
    """会话是否属于该用户（越权校验用）。"""
    with db() as conn:
        row = conn.execute(
            "SELECT 1 FROM conversations WHERE id = ? AND user_id = ?", (conv_id, user_id)
        ).fetchone()
    return row is not None


def delete_conversation(conv_id, user_id):
    """删除会话及其消息；会话不属于该用户时不删任何东西，返回 False。"""
    with db() as conn:
        row = conn.execute(
            "SELECT id FROM conversations WHERE id = ? AND user_id = ?", (conv_id, user_id)
        ).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
        conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
    return True


def get_messages(conv_id, limit=None):
    """取会话消息（按时间正序）。limit 为正整数时只取最近 limit 条（内部倒序查完再反转）。"""
    with db() as conn:
        if limit and int(limit) > 0:
            rows = conn.execute(
                "SELECT id, role, content FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
                (conv_id, int(limit)),
            ).fetchall()
            rows = list(reversed(rows))
        else:
            rows = conn.execute(
                "SELECT id, role, content FROM messages WHERE conversation_id = ? ORDER BY id", (conv_id,)
            ).fetchall()
    return [{"id": r["id"], "role": r["role"], "content": r["content"]} for r in rows]


def add_message(conv_id, role, content):
    with db() as conn:
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content) VALUES (?, ?, ?)",
            (conv_id, role, content),
        )


def set_conversation_title(conv_id, title):
    with db() as conn:
        conn.execute("UPDATE conversations SET title = ? WHERE id = ?", (title, conv_id))


def delete_message(conv_id, message_id):
    """删除一条消息及其所在的「问答对」（不影响其他轮次）。"""
    with db() as conn:
        msg = conn.execute(
            "SELECT id, role FROM messages WHERE id = ? AND conversation_id = ?",
            (message_id, conv_id),
        ).fetchone()
        if not msg:
            return
        conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        if msg["role"] == "user":
            nxt = conn.execute(
                "SELECT id FROM messages WHERE conversation_id = ? AND id > ? ORDER BY id LIMIT 1",
                (conv_id, message_id),
            ).fetchone()
        else:
            nxt = conn.execute(
                "SELECT id FROM messages WHERE conversation_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
                (conv_id, message_id),
            ).fetchone()
        if nxt:
            conn.execute("DELETE FROM messages WHERE id = ?", (nxt["id"],))


# ---------- 记忆 ----------
def upsert_memory(user_id, content):
    """新增或刷新一条记忆，返回记忆 id（向量库按 id 建索引要用）。"""
    with db() as conn:
        conn.execute(
            """INSERT INTO memories (user_id, content) VALUES (?, ?)
               ON CONFLICT(user_id, content) DO UPDATE SET updated_at = datetime('now', 'localtime')""",
            (user_id, content),
        )
        row = conn.execute(
            "SELECT id FROM memories WHERE user_id = ? AND content = ?", (user_id, content)
        ).fetchone()
    return row["id"] if row else None


def list_memories(user_id, limit=None, offset=0):
    """记忆列表（按 id 倒序）。limit 为 None 时返回全部，否则分页。"""
    sql = "SELECT * FROM memories WHERE user_id = ? ORDER BY id DESC"
    params: list = [user_id]
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params += [int(limit), int(offset)]
    with db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def count_memories(user_id):
    with db() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM memories WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]


def get_memory(mem_id, user_id):
    with db() as conn:
        row = conn.execute(
            "SELECT id, content FROM memories WHERE id = ? AND user_id = ?", (mem_id, user_id)
        ).fetchone()
    return dict(row) if row else None


def delete_memory(mem_id, user_id):
    with db() as conn:
        conn.execute("DELETE FROM memories WHERE id = ? AND user_id = ?", (mem_id, user_id))


# ---------- 知识库 ----------
def add_document(user_id, title, content, file_path=None):
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO documents (user_id, title, content, file_path) VALUES (?, ?, ?, ?)",
            (user_id, title, content, file_path),
        )
        return cur.lastrowid


def list_documents(user_id, limit=None, offset=0):
    """文档列表（按 id 倒序）。limit 为 None 时返回全部，否则分页。"""
    sql = "SELECT id, title, created_at, length(content) AS size FROM documents WHERE user_id = ? ORDER BY id DESC"
    params: list = [user_id]
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params += [int(limit), int(offset)]
    with db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def count_documents(user_id):
    with db() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM documents WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]


def get_documents(user_id):
    with db() as conn:
        rows = conn.execute(
            "SELECT id, title, content FROM documents WHERE user_id = ?", (user_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_document(doc_id, user_id):
    with db() as conn:
        row = conn.execute(
            "SELECT id, title, content, file_path FROM documents WHERE id = ? AND user_id = ?", (doc_id, user_id)
        ).fetchone()
    return dict(row) if row else None


def update_document(doc_id, user_id, title, content):
    with db() as conn:
        conn.execute(
            "UPDATE documents SET title = ?, content = ? WHERE id = ? AND user_id = ?",
            (title, content, doc_id, user_id),
        )


def delete_document(doc_id, user_id):
    with db() as conn:
        conn.execute("DELETE FROM documents WHERE id = ? AND user_id = ?", (doc_id, user_id))


# ---------- 插件 ----------
def list_plugins():
    with db() as conn:
        rows = conn.execute("SELECT name, enabled, config FROM plugins").fetchall()
    return [dict(r) for r in rows]


def set_plugin(name, enabled):
    with db() as conn:
        conn.execute(
            """INSERT INTO plugins (name, enabled) VALUES (?, ?)
               ON CONFLICT(name) DO UPDATE SET enabled = excluded.enabled""",
            (name, 1 if enabled else 0),
        )


def upsert_plugin(name, enabled, config="{}"):
    with db() as conn:
        conn.execute(
            """INSERT INTO plugins (name, enabled, config) VALUES (?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET enabled = excluded.enabled, config = excluded.config""",
            (name, 1 if enabled else 0, config),
        )


# ---------- 设置 ----------
def get_setting(key, default=None):
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with db() as conn:
        conn.execute(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (key, str(value)),
        )


# ---------- 用户 ----------
def create_user(username, password_hash, role="user"):
    with db() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                (username, password_hash, role),
            )
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None


def get_user_by_username(username):
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return dict(row) if row else None


def get_user_by_id(user_id):
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def count_users():
    with db() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
    return row["n"]


def list_users():
    """用户列表（管理员用）：带启用状态与会话/文档数量。"""
    with db() as conn:
        rows = conn.execute(
            """
            SELECT u.id, u.username, u.role, u.is_active, u.created_at,
                   (SELECT COUNT(*) FROM conversations c WHERE c.user_id = u.id) AS conversation_count,
                   (SELECT COUNT(*) FROM documents d WHERE d.user_id = u.id) AS document_count,
                   (SELECT COUNT(*) FROM memories m WHERE m.user_id = u.id) AS memory_count
            FROM users u ORDER BY u.id
            """
        ).fetchall()
    return [dict(r) for r in rows]


def set_user_active(user_id, active: bool):
    """启用/禁用账号。禁用时同时递增 token_version，避免重新启用后旧 token 复活。"""
    with db() as conn:
        if active:
            cur = conn.execute("UPDATE users SET is_active = 1 WHERE id = ?", (user_id,))
        else:
            cur = conn.execute(
                "UPDATE users SET is_active = 0, token_version = COALESCE(token_version, 0) + 1 WHERE id = ?",
                (user_id,),
            )
        return cur.rowcount > 0


def set_user_role(user_id, role: str):
    with db() as conn:
        cur = conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        return cur.rowcount > 0


def update_user_password(user_id, password_hash: str):
    """更新密码哈希并递增 token_version（已签发的旧 token 立即失效）。"""
    with db() as conn:
        cur = conn.execute(
            "UPDATE users SET password_hash = ?, token_version = COALESCE(token_version, 0) + 1 WHERE id = ?",
            (password_hash, user_id),
        )
        return cur.rowcount > 0


def count_active_admins(exclude_user_id=None):
    with db() as conn:
        if exclude_user_id is None:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND is_active = 1"
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?",
                (exclude_user_id,),
            ).fetchone()
    return row["n"]


def delete_user(user_id):
    """彻底删除用户及其全部业务数据（消息、会话、记忆、文档、审计、用量、Key、偏好）。"""
    with db() as conn:
        conn.execute(
            "DELETE FROM messages WHERE conversation_id IN "
            "(SELECT id FROM conversations WHERE user_id = ?)",
            (user_id,),
        )
        for table in (
            "conversations", "memories", "documents", "audit_logs",
            "token_usage", "user_api_keys", "user_settings",
        ):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))


# ---------- 用户 API Key（只存密文与打码提示，不存明文） ----------
def set_user_api_key(user_id, provider, key_ciphertext, key_hint):
    with db() as conn:
        conn.execute(
            """INSERT INTO user_api_keys (user_id, provider, key_ciphertext, key_hint)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id, provider) DO UPDATE SET
                   key_ciphertext = excluded.key_ciphertext,
                   key_hint = excluded.key_hint,
                   updated_at = datetime('now', 'localtime')""",
            (user_id, provider, key_ciphertext, key_hint),
        )


def get_user_api_key(user_id, provider):
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM user_api_keys WHERE user_id = ? AND provider = ?",
            (user_id, provider),
        ).fetchone()
    return dict(row) if row else None


def list_user_api_keys(user_id):
    with db() as conn:
        rows = conn.execute(
            "SELECT provider, key_hint, created_at, updated_at FROM user_api_keys WHERE user_id = ?",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_user_api_key(user_id, provider):
    with db() as conn:
        cur = conn.execute(
            "DELETE FROM user_api_keys WHERE user_id = ? AND provider = ?",
            (user_id, provider),
        )
        return cur.rowcount > 0


# ---------- 用户个人偏好设置（NULL 表示沿用平台默认） ----------
USER_SETTING_COLUMNS = ("temperature", "max_tokens", "system_prompt", "auto_memory")


def get_user_settings(user_id):
    """读取某个用户的个人偏好覆盖项；没有记录时返回空 dict。"""
    with db() as conn:
        row = conn.execute(
            "SELECT temperature, max_tokens, system_prompt, auto_memory FROM user_settings WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row else {}


def update_user_settings(user_id, updates: dict):
    """更新个人偏好：只写入 updates 中出现的列；值为 None 表示清除该覆盖项（回退平台默认）。"""
    cols = [c for c in USER_SETTING_COLUMNS if c in updates]
    with db() as conn:
        conn.execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (user_id,))
        if cols:
            sets = ", ".join(f"{c} = ?" for c in cols)
            conn.execute(
                f"UPDATE user_settings SET {sets}, updated_at = datetime('now', 'localtime') WHERE user_id = ?",
                [updates[c] for c in cols] + [user_id],
            )


def delete_user_settings(user_id):
    """清空某个用户的全部个人覆盖项（恢复全部平台默认）。"""
    with db() as conn:
        conn.execute("DELETE FROM user_settings WHERE user_id = ?", (user_id,))


# ---------- 审计日志 ----------
def add_audit_log(user_id, session_id, user_input, final_output, tool_calls, latency_ms, status):
    with db() as conn:
        conn.execute(
            """INSERT INTO audit_logs (user_id, session_id, user_input, final_output, tool_calls, latency_ms, status)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (user_id, session_id, user_input, final_output,
             json.dumps(tool_calls or [], ensure_ascii=False), latency_ms, status),
        )


def list_audit_logs(user_id=None, limit=50, offset=0, include_deleted=True):
    """查审计日志，返回 (rows, total)。

    user_id 为 None 时查全部（管理员用），否则只看某个用户。
    include_deleted=False 时过滤掉用户软删除的记录（普通用户视图用）；管理员视图传 True，仍能看到并带 deleted_by_user 标记。
    limit/offset 用于分页，按 id 倒序（最新在前）。
    """
    clauses: list[str] = []
    params: list = []
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(user_id)
    if not include_deleted:
        clauses.append("deleted_by_user = 0")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM audit_logs{where}", params
        ).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM audit_logs{where} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    return [dict(r) for r in rows], total


def get_audit_log(log_id):
    with db() as conn:
        row = conn.execute("SELECT * FROM audit_logs WHERE id = ?", (log_id,)).fetchone()
    return dict(row) if row else None


def soft_delete_audit_log(log_id, user_id):
    """用户软删除自己的记录：只标记 deleted_by_user=1，管理员视图仍可见。"""
    with db() as conn:
        cur = conn.execute(
            "UPDATE audit_logs SET deleted_by_user = 1 WHERE id = ? AND user_id = ?",
            (log_id, user_id),
        )
        return cur.rowcount > 0


def delete_audit_log(log_id):
    """管理员硬删除：物理删除，双方都不可见。"""
    with db() as conn:
        cur = conn.execute("DELETE FROM audit_logs WHERE id = ?", (log_id,))
        return cur.rowcount > 0


def cleanup_audit_logs(retention_days=30, max_rows=5000):
    """按保留策略清理审计日志，返回 (按天数删除条数, 按条数上限删除条数)。

    - retention_days：删除早于 N 天的记录；<= 0 表示不按天数清理
    - max_rows：最多保留最近 N 条（按 id 倒序）；<= 0 表示不限制条数
    """
    deleted_by_age = 0
    deleted_by_count = 0
    with db() as conn:
        if retention_days and int(retention_days) > 0:
            cur = conn.execute(
                "DELETE FROM audit_logs WHERE created_at < datetime('now', 'localtime', ?)",
                (f"-{int(retention_days)} days",),
            )
            deleted_by_age = max(cur.rowcount, 0)
        if max_rows and int(max_rows) > 0:
            cur = conn.execute(
                """DELETE FROM audit_logs WHERE id NOT IN (
                       SELECT id FROM audit_logs ORDER BY id DESC LIMIT ?
                   )""",
                (int(max_rows),),
            )
            deleted_by_count = max(cur.rowcount, 0)
    return deleted_by_age, deleted_by_count


# ---------- Token 用量统计 ----------
def add_token_usage(user_id, session_id, kind, model, prompt_tokens, completion_tokens,
                    cached_tokens, total_tokens, cost):
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO token_usage
               (user_id, session_id, kind, model, prompt_tokens, completion_tokens,
                cached_tokens, total_tokens, cost)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, session_id, kind, model, int(prompt_tokens), int(completion_tokens),
             int(cached_tokens), int(total_tokens), float(cost)),
        )
        return cur.lastrowid


def _usage_where(user_id=None, since_days=None, prefix=""):
    clauses: list[str] = []
    params: list = []
    if user_id is not None:
        clauses.append(f"{prefix}user_id = ?")
        params.append(user_id)
    if since_days and int(since_days) > 0:
        clauses.append(f"{prefix}created_at >= datetime('now', 'localtime', ?)")
        params.append(f"-{int(since_days)} days")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


def get_usage_summary(user_id=None, since_days=None):
    """用量汇总：请求数、输入/输出/缓存 token、总 token、估算费用（元）。"""
    where, params = _usage_where(user_id, since_days)
    with db() as conn:
        row = conn.execute(
            f"""SELECT COUNT(*) AS requests,
                       COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                       COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                       COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                       COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost), 0) AS cost
                FROM token_usage{where}""",
            params,
        ).fetchone()
    return dict(row)


def get_usage_by_day(user_id=None, days=30):
    """按天汇总（升序，只返回有记录的日期）。"""
    where, params = _usage_where(user_id, days)
    with db() as conn:
        rows = conn.execute(
            f"""SELECT date(created_at) AS date, COUNT(*) AS requests,
                       COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                       COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                       COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost), 0) AS cost
                FROM token_usage{where}
                GROUP BY date(created_at) ORDER BY date ASC""",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_usage_by_kind(user_id=None, since_days=None):
    """按来源拆分：chat（对话）/ memory（记忆提取）/ moderation（内容审核）。"""
    where, params = _usage_where(user_id, since_days)
    with db() as conn:
        rows = conn.execute(
            f"""SELECT kind, COUNT(*) AS requests,
                       COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                       COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                       COALESCE(SUM(total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(cost), 0) AS cost
                FROM token_usage{where}
                GROUP BY kind ORDER BY cost DESC""",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_usage_by_user(days=None):
    """管理员视图：每个用户的用量汇总（没有用量的用户也列出，显示 0）。"""
    join_cond = ""
    params: list = []
    if days and int(days) > 0:
        join_cond = " AND t.created_at >= datetime('now', 'localtime', ?)"
        params.append(f"-{int(days)} days")
    with db() as conn:
        rows = conn.execute(
            f"""SELECT u.id AS user_id, u.username, COUNT(t.id) AS requests,
                       COALESCE(SUM(t.prompt_tokens), 0) AS prompt_tokens,
                       COALESCE(SUM(t.completion_tokens), 0) AS completion_tokens,
                       COALESCE(SUM(t.total_tokens), 0) AS total_tokens,
                       COALESCE(SUM(t.cost), 0) AS cost
                FROM users u LEFT JOIN token_usage t ON t.user_id = u.id{join_cond}
                GROUP BY u.id ORDER BY cost DESC, u.id ASC""",
            params,
        ).fetchall()
    return [dict(r) for r in rows]
