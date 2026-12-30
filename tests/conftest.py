"""pytest 公共夹具：临时数据库 + Flask 测试客户端 + 不联网的 LLM/embedding/MCP 桩。

所有用例都在临时目录的 SQLite 上运行，不会碰真实 storage/llmops.db。
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 周期拉长，只保留启动时清理一次，避免测试期间后台线程频繁操作临时库
os.environ.setdefault("AUDIT_CLEANUP_INTERVAL_SECONDS", "86400")

# 必须在导入应用前替换 DB_PATH
tmp_dir = Path(tempfile.mkdtemp(prefix="llmops_pytest_"))
from internal.service import storage  # noqa: E402
from internal.service.rate_limit import limiter as _rate_limiter  # noqa: E402

storage.DB_PATH = tmp_dir / "test.db"

# 跳过 MCP 启动（npx 联网）与记忆向量网络调用
from internal.service.mcp_tools import McpToolProvider  # noqa: E402

McpToolProvider.start = lambda self: None
McpToolProvider.get_tools = lambda self, *a, **k: []

from internal.service.rag_service import RagService  # noqa: E402

# 向量库与上传目录也指向临时目录：备份/恢复类用例不会碰到真实 storage
from internal.service import loaders as _loaders  # noqa: E402
from internal.service import rag_service as _rag_module  # noqa: E402

_loaders.UPLOAD_DIR = tmp_dir / "uploads"
_rag_module.CHROMA_DIR = tmp_dir / "chroma"

# 接口/聊天测试默认不联网：把 RAG 的读写与检索方法替换成桩。
# 需要测真实 RAG 实现时用 real_rag_methods fixture 恢复原始方法。
RAG_MUTATING = ["add_document", "delete_document", "update_document", "add_memory", "delete_memory"]
_RAG_ORIGINALS = {name: getattr(RagService, name) for name in RAG_MUTATING}


def _rag_noop(self, *args, **kwargs):
    return None


for _name in RAG_MUTATING:
    setattr(RagService, _name, _rag_noop)
RagService.retrieve_hybrid = lambda self, *a, **k: []
RagService.retrieve_memories = lambda self, *a, **k: []
RagService.reindex_user = lambda self, user_id: {"documents": 0, "memories": 0, "enabled": False}
RagService.delete_user_vectors = lambda self, user_id: None

import app.http.app as appmod  # noqa: E402  （触发建表，必须在 patch 之后）

# 停掉审计清理后台线程（否则它启动时的那次清理会和首个用例建/清库并发，偶发 database locked/readonly）
_sched = getattr(appmod, "_audit_cleanup_scheduler", None)
if _sched is not None:
    _sched.stop()
    _t = getattr(_sched, "_thread", None)
    if _t is not None:
        _t.join(timeout=5)

flask_app = appmod.app
flask_app.config["TESTING"] = True

# 上传文件写到临时目录，不污染真实 storage/uploads
from internal.handler import data_handler as _data_handler  # noqa: E402

_data_handler.UPLOAD_DIR = tmp_dir / "uploads"


@pytest.fixture(autouse=True)
def clean_db():
    """每个用例前清空业务表、恢复默认设置/插件，并重置内存限流计数。"""
    _rate_limiter.reset()
    with storage.db() as conn:
        for table in ("messages", "conversations", "memories", "documents",
                      "audit_logs", "token_usage", "user_api_keys", "user_settings",
                      "users", "settings", "plugins"):
            conn.execute(f"DELETE FROM {table}")
    storage.init_db()
    yield


@pytest.fixture()
def client():
    with flask_app.test_client() as c:
        yield c


@pytest.fixture()
def register(client):
    def _register(username, password="abc1234567"):
        resp = client.post("/auth/register", json={"username": username, "password": password})
        assert resp.status_code == 201, resp.get_json()
        return resp.get_json()

    return _register


@pytest.fixture()
def login(client):
    def _login(username, password="abc1234567"):
        resp = client.post("/auth/login", json={"username": username, "password": password})
        assert resp.status_code == 200, resp.get_json()
        return resp.get_json()["token"]

    return _login


@pytest.fixture()
def real_rag_methods(monkeypatch):
    """恢复 RagService 的真实读写方法（不恢复检索方法），用于向量 id 单测。"""
    for name, fn in _RAG_ORIGINALS.items():
        monkeypatch.setattr(RagService, name, fn)
