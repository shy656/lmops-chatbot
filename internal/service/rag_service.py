"""RAG 服务：用 LangChain 写法做语义检索（支持按用户自备智谱 Key）。

- 向量化：OpenAIEmbeddings 指向智谱（OpenAI 兼容，换 base_url 即可）
- 向量库：Chroma（持久化到 storage/chroma，共用集合、按 user_id 过滤）
- 检索：similarity_search 取 top-k；向量不可用时由上层降级为关键词检索
- Key 解析：用户自己填的智谱 Key 优先；管理员或关闭「必须自备智谱 Key」时可回退平台 Key；
  普通用户未填且不允许回退时，自动退回关键词检索（不消耗平台 embedding 额度）
"""

import hashlib
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.settings import Settings
from internal.service import key_vault, storage
from internal.service.knowledge import _tokenize
from langchain_text_splitters import RecursiveCharacterTextSplitter

logger = logging.getLogger(__name__)

CHROMA_DIR = Path(__file__).resolve().parents[2] / "storage" / "chroma"

# 中文友好的分割器：优先按段落/换行/句号等边界切，而不是硬按字数切
_SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=300,
    chunk_overlap=50,
    separators=["\n\n", "\n", "。", "！", "？", "；", "，", "、", " ", ""],
)


@dataclass
class RagService:
    """语义检索服务（懒加载，按用户解析 embedding Key；无可用 Key 时降级关键词检索）。"""

    settings: Settings
    _store: Any = field(default=None, init=False, repr=False)
    _memory_store: Any = field(default=None, init=False, repr=False)
    _emb_cache: dict = field(default_factory=dict, init=False, repr=False)
    _lock: Any = field(default_factory=threading.Lock, init=False, repr=False)

    # ---------- Key 解析与 embedding ----------
    @property
    def enabled(self) -> bool:
        """平台是否配置了智谱 key（用于离线评测/脚本判断）。"""
        return bool(self.settings.zhipu_api_key)

    def _resolve_zhipu_key(self, user_id: int | None) -> str | None:
        """解析当前用户可用的智谱 Key：用户自填 > 平台 Key（仅管理员或允许回退时）。"""
        if user_id is not None:
            row = storage.get_user_api_key(user_id, "zhipu")
            if row:
                try:
                    return key_vault.decrypt_api_key(row["key_ciphertext"])
                except ValueError:
                    logger.warning("用户 %s 的智谱 API Key 无法解密，已跳过语义检索", user_id)
                    return None

        platform_key = self.settings.zhipu_api_key
        if not platform_key:
            return None
        if user_id is None:
            # 离线评测 / 脚本：直接使用平台 Key
            return platform_key
        user = storage.get_user_by_id(user_id)
        if user is None:
            # 内部评测/脚本等非真实用户调用：直接使用平台 Key
            return platform_key
        if user.get("role") == "admin":
            return platform_key
        if not getattr(self.settings, "require_user_zhipu_key", True):
            return platform_key
        return None

    def enabled_for(self, user_id: int | None) -> bool:
        """某个用户是否启用了向量检索（有可用智谱 Key）。"""
        return bool(self._resolve_zhipu_key(user_id))

    def _embeddings_for(self, user_id: int | None):
        """按用户 Key 构造 OpenAIEmbeddings（缓存按 Key 摘要区分，不落日志）。"""
        key = self._resolve_zhipu_key(user_id)
        if not key:
            return None
        cache_key = hashlib.sha256(key.encode("utf-8")).hexdigest()
        emb = self._emb_cache.get(cache_key)
        if emb is None:
            from langchain_openai import OpenAIEmbeddings

            emb = OpenAIEmbeddings(
                model=self.settings.zhipu_embedding_model,
                api_key=key,
                base_url=self.settings.zhipu_base_url,
            )
            self._emb_cache[cache_key] = emb
        return emb

    def _ensure(self):
        """懒加载向量库（加锁，避免后台记忆线程与请求线程重复初始化）。

        这里的 embedding_function 只是 Chroma 构造所需占位：所有写入/查询都会传入
        按用户 Key 现场计算好的向量，不会调用占位 embedding。
        """
        if self._store is not None and self._memory_store is not None:
            return
        with self._lock:
            if self._store is not None and self._memory_store is not None:
                return
            from langchain_chroma import Chroma
            from langchain_openai import OpenAIEmbeddings

            CHROMA_DIR.mkdir(parents=True, exist_ok=True)
            placeholder = OpenAIEmbeddings(
                model=self.settings.zhipu_embedding_model,
                api_key=self.settings.zhipu_api_key or "MISSING_API_KEY",
                base_url=self.settings.zhipu_base_url,
            )
            self._store = Chroma(
                collection_name="llmops_documents",
                embedding_function=placeholder,
                persist_directory=str(CHROMA_DIR),
            )
            self._memory_store = Chroma(
                collection_name="llmops_memories",
                embedding_function=placeholder,
                persist_directory=str(CHROMA_DIR),
            )

    def reset_store(self):
        """丢弃已打开的向量库客户端（数据恢复后调用，下次使用会重新打开目录）。"""
        with self._lock:
            self._store = None
            self._memory_store = None
            self._emb_cache.clear()

    @staticmethod
    def _doc_where(user_id: int, doc_id: int) -> dict:
        """按文档主键定位向量（不再用 title，同名文档不会互相覆盖/误删）。"""
        return {"$and": [{"doc_id": int(doc_id)}, {"user_id": int(user_id)}]}

    @staticmethod
    def _store_add(store, ids: list[str], texts: list[str], vectors: list, metadatas: list[dict]):
        """把已计算好的向量写入向量库。

        注意：langchain_chroma 的 add_texts 会忽略外部传入的 embeddings，总是调用绑定的
        embedding_function；所以这里优先直接写底层 collection，确保用的是当前用户 Key 算的向量。
        测试中的 FakeStore 没有 _collection 时回退到 add_texts。
        """
        collection = getattr(store, "_collection", None)
        if collection is not None:
            collection.upsert(ids=ids, embeddings=vectors, documents=texts, metadatas=metadatas)
        else:
            store.add_texts(texts=texts, embeddings=vectors, metadatas=metadatas, ids=ids)

    def _add_chunks(self, user_id: int, doc_id: int, title: str, content: str):
        """切块 + 按用户 Key 向量化 + 存入向量库（内部方法，需先 _ensure）。"""
        emb = self._embeddings_for(user_id)
        if emb is None:
            return
        chunks = _SPLITTER.split_text(content)
        if not chunks:
            return
        vectors = emb.embed_documents(chunks)
        self._store_add(
            self._store,
            ids=[f"u{int(user_id)}-d{int(doc_id)}-{i}" for i in range(len(chunks))],
            texts=chunks,
            vectors=vectors,
            metadatas=[
                {"doc_id": int(doc_id), "title": title, "user_id": int(user_id)}
                for _ in chunks
            ],
        )

    # ---------- 文档向量 ----------
    def add_document(self, user_id: int, doc_id: int, title: str, content: str):
        """新增文档：按 doc_id 清旧向量 + 向量化入库。无可用 Key 或失败时跳过。"""
        if not self.enabled_for(user_id):
            return
        try:
            self._ensure()
            self._store.delete(where=self._doc_where(user_id, doc_id))
            self._add_chunks(user_id, doc_id, title, content)
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def update_document(self, user_id: int, doc_id: int, title: str, content: str, old_title: str | None = None):
        """改文档：按 doc_id 删旧向量（兼容旧数据时按 old_title 兜底）+ 重新向量化。"""
        if not self.enabled_for(user_id):
            return
        try:
            self._ensure()
            self.delete_document(user_id, doc_id, title=old_title)
            self._add_chunks(user_id, doc_id, title, content)
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def delete_document(self, user_id: int, doc_id: int, title: str | None = None):
        """按 doc_id 删除文档向量；旧版本（元数据无 doc_id）用 title 兜底清理。"""
        try:
            self._ensure()
            where = self._doc_where(user_id, doc_id)
            got = self._store.get(where=where)
            if got and got.get("ids"):
                self._store.delete(where=where)
            elif title:
                # 兼容旧数据：旧版向量 id 是 "user_id-title-i"、元数据没有 doc_id
                self._store.delete(where={"$and": [{"title": title}, {"user_id": int(user_id)}]})
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def retrieve(self, query: str, top_k: int = 3, user_id: int | None = None) -> list[str]:
        """语义检索（不按用户过滤，供离线评测/调试），失败或无 Key 返回空列表。"""
        emb = self._embeddings_for(user_id)
        if emb is None:
            return []
        try:
            self._ensure()
            qvec = emb.embed_query(query)
            docs = self._store.similarity_search_by_vector(qvec, k=top_k)
            return [d.page_content for d in docs]
        except Exception:
            logger.exception("RAG 检索失败，已降级返回空结果")
            return []

    def retrieve_with_meta(self, query: str, top_k: int = 3, user_id: int | None = None) -> list[tuple[str, str]]:
        """检索并返回 (标题, 内容) 列表，用于召回测试 / 调试。"""
        emb = self._embeddings_for(user_id)
        if emb is None:
            return []
        try:
            self._ensure()
            qvec = emb.embed_query(query)
            docs = self._store.similarity_search_by_vector(qvec, k=top_k)
            return [(d.metadata.get("title", ""), d.page_content) for d in docs]
        except Exception:
            logger.exception("RAG 检索失败，已降级返回空结果")
            return []

    # ---------- 混合检索 ----------
    def _keyword_search(self, query: str, all_docs: dict, top_k: int) -> list:
        """关键词检索：对全部 chunk 按 token 重叠打分（轻量 BM25）。"""
        q_tokens = _tokenize(query)
        scored = []
        documents = all_docs.get("documents", [])
        metadatas = all_docs.get("metadatas", [])
        for i, content in enumerate(documents):
            tokens = _tokenize(content)
            overlap = len(q_tokens & tokens)
            if overlap == 0:
                continue
            score = overlap / (len(tokens) ** 0.5)
            title = metadatas[i].get("title", "") if i < len(metadatas) else ""
            scored.append((score, title, content))
        scored.sort(key=lambda x: -x[0])
        return scored[:top_k]

    def _rrf(self, vector_results: list, keyword_results: list, top_k: int, k: int = 60) -> list:
        """RRF（倒数排名融合）：按每个结果在两边的排名给分累加。"""
        scores: dict = {}
        items: dict = {}
        for rank, (content, title) in enumerate(vector_results):
            key = content
            scores[key] = scores.get(key, 0) + 1.0 / (k + rank + 1)
            items[key] = (title, content)
        for rank, (_, title, content) in enumerate(keyword_results):
            key = content
            scores[key] = scores.get(key, 0) + 1.0 / (k + rank + 1)
            items[key] = (title, content)
        ranked = sorted(scores.items(), key=lambda x: -x[1])
        return [items[key] for key, _ in ranked[:top_k]]

    def _vector_search(self, user_id: int, qvec: list[float], fetch_k: int) -> list[tuple[str, str]]:
        """向量检索，返回 [(内容, 标题)]，按距离升序（越靠前越相关）。"""
        raw = self._store._collection.query(
            query_embeddings=[qvec],
            n_results=fetch_k,
            where={"user_id": int(user_id)},
            include=["documents", "metadatas"],
        )
        documents = (raw.get("documents") or [[]])[0]
        metadatas = (raw.get("metadatas") or [[]])[0]
        results = []
        for i, content in enumerate(documents):
            meta = metadatas[i] if i < len(metadatas) and metadatas[i] else {}
            results.append((content, meta.get("title", "")))
        return results

    def retrieve_hybrid(self, user_id: int, query: str, top_k: int = 3) -> list:
        """混合检索（向量 + 关键词，RRF 融合），返回 (标题, 内容) 列表。"""
        emb = self._embeddings_for(user_id)
        if emb is None:
            return []
        try:
            self._ensure()
            qvec = emb.embed_query(query)
            fetch_k = max(top_k * 3, 6)
            vector_results = self._vector_search(user_id, qvec, fetch_k)
            all_docs = self._store.get(where={"user_id": int(user_id)})
            keyword_results = self._keyword_search(query, all_docs, fetch_k)
            return self._rrf(vector_results, keyword_results, top_k)
        except Exception:
            logger.exception("RAG 检索失败，已降级返回空结果")
            return []

    # ---------- 记忆向量化（短文本，不切块，每条一个向量） ----------
    @staticmethod
    def _memory_vector_id(user_id: int, memory_id: int | None, content: str) -> str:
        """记忆向量 id：优先用记忆主键，避免把整条 content 拼进 id（过长且变更即变）。"""
        if memory_id is not None:
            return f"u{int(user_id)}-m{int(memory_id)}"
        digest = hashlib.md5(content.encode("utf-8")).hexdigest()[:16]
        return f"u{int(user_id)}-mh-{digest}"

    def add_memory(self, user_id: int, content: str, memory_id: int | None = None):
        """把一条记忆按用户 Key 向量化存入记忆向量库。"""
        emb = self._embeddings_for(user_id)
        if emb is None:
            return
        try:
            self._ensure()
            key = self._memory_vector_id(user_id, memory_id, content)
            meta: dict = {"user_id": int(user_id)}
            if memory_id is not None:
                meta["memory_id"] = int(memory_id)
            vector = emb.embed_documents([content])[0]
            self._memory_store.delete(ids=[key])
            self._store_add(
                self._memory_store, ids=[key], texts=[content], vectors=[vector], metadatas=[meta]
            )
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def delete_memory(self, user_id: int, content: str, memory_id: int | None = None):
        """从记忆向量库删除一条记忆（同时兼容清理旧版 id）。"""
        try:
            self._ensure()
            ids = [self._memory_vector_id(user_id, memory_id, content)]
            if memory_id is not None:
                ids.append(f"{int(user_id)}-{content}")   # 旧版 id，升级后顺手清掉
            self._memory_store.delete(ids=ids)
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def retrieve_memories(self, user_id: int, query: str, top_k: int = 3) -> list[str]:
        """语义检索记忆，返回最相关的 top_k 条记忆内容。"""
        emb = self._embeddings_for(user_id)
        if emb is None:
            return []
        try:
            self._ensure()
            qvec = emb.embed_query(query)
            docs = self._memory_store.similarity_search_by_vector(
                qvec, k=top_k, filter={"user_id": int(user_id)}
            )
            return [d.page_content for d in docs]
        except Exception:
            logger.exception("RAG 检索失败，已降级返回空结果")
            return []

    # ---------- 用户级维护：重建索引 / 清理 ----------
    def reindex_user(self, user_id: int) -> dict:
        """按当前可用 Key 重建某个用户全部文档和记忆的向量（保存智谱 Key 后调用）。"""
        if not self.enabled_for(user_id):
            return {"documents": 0, "memories": 0, "enabled": False}
        docs = storage.get_documents(user_id)
        for doc in docs:
            self.add_document(user_id, doc["id"], doc["title"], doc["content"])
        memories = storage.list_memories(user_id)
        for mem in memories:
            self.add_memory(user_id, mem["content"], mem["id"])
        return {"documents": len(docs), "memories": len(memories), "enabled": True}

    def delete_user_vectors(self, user_id: int):
        """删除某个用户的全部文档与记忆向量（管理员删除账号时调用）。"""
        try:
            self._ensure()
            where = {"user_id": int(user_id)}
            for store in (self._store, self._memory_store):
                if store is None:
                    continue
                got = store.get(where=where)
                if got and got.get("ids"):
                    store.delete(where=where)
        except Exception:
            logger.exception("清理用户向量失败，已跳过（user_id=%s）", user_id)
