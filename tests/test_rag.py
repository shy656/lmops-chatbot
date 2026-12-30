"""RAG 测试：关键词降级、向量 id 改用 doc_id / memory_id、旧数据兜底删除。"""

from types import SimpleNamespace

from internal.service import storage
from internal.service.chat_service import ChatService
from internal.service.rag_service import RagService


class FakeStore:
    def __init__(self):
        self.rows = {}       # id -> metadata
        self.added = []      # (texts, metadatas, ids)
        self.deleted = []    # (where, ids)

    @staticmethod
    def _match(meta, where):
        if not where:
            return True
        if "$and" in where:
            return all(FakeStore._match(meta, c) for c in where["$and"])
        return all(meta.get(k) == v for k, v in where.items())

    def add_texts(self, texts, metadatas=None, ids=None, embeddings=None):
        texts, metadatas, ids = list(texts), list(metadatas or []), list(ids or [])
        self.added.append((texts, metadatas, ids))
        for i, meta in zip(ids, metadatas):
            self.rows[i] = dict(meta)

    def get(self, where=None):
        ids = [i for i, meta in self.rows.items() if self._match(meta, where)]
        return {"ids": ids, "documents": ["" for _ in ids], "metadatas": [self.rows[i] for i in ids]}

    def delete(self, where=None, ids=None):
        self.deleted.append((where, ids))
        if ids:
            for i in ids:
                self.rows.pop(i, None)
        if where:
            for i in [i for i, meta in self.rows.items() if self._match(meta, where)]:
                self.rows.pop(i, None)


class FakeEmbeddings:
    def embed_documents(self, texts):
        return [[0.1, 0.2] for _ in texts]

    def embed_query(self, text):
        return [0.1, 0.2]


def _new_rag():
    settings = SimpleNamespace(
        zhipu_api_key="k", zhipu_embedding_model="m", zhipu_base_url="u",
        require_user_zhipu_key=False,
    )
    rag = RagService(settings)
    rag._store = FakeStore()
    rag._memory_store = FakeStore()
    rag._embeddings_for = lambda user_id: FakeEmbeddings()
    return rag


def test_document_vector_ids_use_doc_id_not_title(real_rag_methods):
    rag = _new_rag()
    store = rag._store

    # 两篇同名文档：各自按 doc_id 建向量，互不覆盖
    rag.add_document(7, 42, "同名文档", "检索增强生成（RAG）先检索再生成。")
    rag.add_document(7, 43, "同名文档", "第二篇同名文档的内容也不一样。")

    texts, metas, ids = store.added[0]
    assert ids[0].startswith("u7-d42-")
    assert metas[0] == {"doc_id": 42, "title": "同名文档", "user_id": 7}
    assert any(i.startswith("u7-d43-") for i in store.rows)
    assert any(i.startswith("u7-d42-") for i in store.rows)

    # 删除只会按 doc_id 删掉 42，43 仍在
    rag.delete_document(7, 42, title="同名文档")
    assert store.deleted[-1][0] == {"$and": [{"doc_id": 42}, {"user_id": 7}]}
    assert not any(i.startswith("u7-d42-") for i in store.rows)
    assert any(i.startswith("u7-d43-") for i in store.rows)

    # 更新：删旧向量后以同一 doc_id 重建，标题更新
    rag.update_document(7, 43, "新标题", "更新后的内容。", old_title="同名文档")
    assert store.deleted[-1][0] == {"$and": [{"doc_id": 43}, {"user_id": 7}]}
    meta = next(m for i, m in store.rows.items() if i.startswith("u7-d43-"))
    assert meta["title"] == "新标题" and meta["doc_id"] == 43

    # 旧版数据（没有 doc_id 元数据）删除时按 title 兜底
    store.rows.clear()
    rag.delete_document(7, 99, title="老标题")
    assert store.deleted[-1][0] == {"$and": [{"title": "老标题"}, {"user_id": 7}]}


def test_memory_vector_ids_use_memory_id(real_rag_methods):
    rag = _new_rag()
    store = rag._memory_store

    rag.add_memory(7, "用户喜欢打篮球", memory_id=5)
    texts, metas, ids = store.added[-1]
    assert ids == ["u7-m5"]
    assert metas == [{"user_id": 7, "memory_id": 5}]

    rag.delete_memory(7, "用户喜欢打篮球", memory_id=5)
    _, ids_deleted = store.deleted[-1]
    assert ids_deleted == ["u7-m5", "7-用户喜欢打篮球"]  # 新版 id + 旧版 id 兼容清理


def test_build_messages_falls_back_to_keyword_search():
    """向量检索返回空（未配 key / 失败）时，应降级用关键词从 SQLite 里找记忆和资料。"""
    user_id = 42
    storage.upsert_memory(user_id, "用户喜欢打篮球")
    storage.add_document(user_id, "员工手册", "公司年假为 15 天，病假需要提供证明。")

    svc = ChatService(
        llm_factory=SimpleNamespace(for_user=lambda user_id: None),
        settings=SimpleNamespace(),
        rag_service=SimpleNamespace(
            retrieve_memories=lambda *a, **k: [],
            retrieve_hybrid=lambda *a, **k: [],
        ),
        mcp_tools=SimpleNamespace(get_tools=lambda: []),
    )
    messages = svc._build_messages(user_id, "公司年假有几天？另外我喜欢什么运动？", None, None)
    system_prompt = messages[0].content

    assert "长期记忆" in system_prompt and "用户喜欢打篮球" in system_prompt
    assert "知识库" in system_prompt and "公司年假为 15 天" in system_prompt
