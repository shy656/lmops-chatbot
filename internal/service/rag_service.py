"""RAG 服务：用 LangChain 写法做语义检索。

- 向量化：OpenAIEmbeddings 指向智谱（OpenAI 兼容，换 base_url 即可）
- 向量库：Chroma（持久化到 storage/chroma）
- 检索：similarity_search 取 top-k
"""

import hashlib
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.settings import Settings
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
    """语义检索服务（懒加载，未配置智谱 key 时自动降级为不启用）。"""

    settings: Settings
    _embeddings: Any = field(default=None, init=False, repr=False)
    _store: Any = field(default=None, init=False, repr=False)
    _memory_store: Any = field(default=None, init=False, repr=False)
    _lock: Any = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def enabled(self) -> bool:
        """是否配置了智谱 key。"""
        return bool(self.settings.zhipu_api_key)

    def _ensure(self):
        """懒加载 embedding + 向量库（加锁，避免后台记忆线程与请求线程重复初始化）。"""
        if self._store is not None:
            return
        if not self.enabled:
            raise RuntimeError("未配置 ZHIPU_API_KEY")
        with self._lock:
            if self._store is not None:
                return
            from langchain_chroma import Chroma
            from langchain_openai import OpenAIEmbeddings

            CHROMA_DIR.mkdir(parents=True, exist_ok=True)
            self._embeddings = OpenAIEmbeddings(
                model=self.settings.zhipu_embedding_model,
                api_key=self.settings.zhipu_api_key,
                base_url=self.settings.zhipu_base_url,
            )
            self._store = Chroma(
                collection_name="llmops_documents",
                embedding_function=self._embeddings,
                persist_directory=str(CHROMA_DIR),
            )
            self._memory_store = Chroma(
                collection_name="llmops_memories",
                embedding_function=self._embeddings,
                persist_directory=str(CHROMA_DIR),
            )

    @staticmethod
    def _doc_where(user_id: int, doc_id: int) -> dict:
        """按文档主键定位向量（不再用 title，同名文档不会互相覆盖/误删）。"""
        return {"$and": [{"doc_id": int(doc_id)}, {"user_id": int(user_id)}]}

    def _add_chunks(self, user_id: int, doc_id: int, title: str, content: str):
        """切块 + 向量化 + 存入向量库（内部方法，需先 _ensure）。"""
        chunks = _SPLITTER.split_text(content)
        if chunks:
            self._store.add_texts(
                texts=chunks,
                metadatas=[
                    {"doc_id": int(doc_id), "title": title, "user_id": int(user_id)}
                    for _ in chunks
                ],
                ids=[f"u{int(user_id)}-d{int(doc_id)}-{i}" for i in range(len(chunks))],
            )

    def add_document(self, user_id: int, doc_id: int, title: str, content: str):
        """新增文档：按 doc_id 清旧向量 + 向量化入库。未配置 key 或失败时跳过。"""
        if not self.enabled:
            return
        try:
            self._ensure()
            self._store.delete(where=self._doc_where(user_id, doc_id))
            self._add_chunks(user_id, doc_id, title, content)
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def update_document(self, user_id: int, doc_id: int, title: str, content: str, old_title: str | None = None):
        """改文档：按 doc_id 删旧向量（兼容旧数据时按 old_title 兜底）+ 重新向量化。"""
        if not self.enabled:
            return
        try:
            self._ensure()
            self.delete_document(user_id, doc_id, title=old_title)
            self._add_chunks(user_id, doc_id, title, content)
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def delete_document(self, user_id: int, doc_id: int, title: str | None = None):
        """按 doc_id 删除文档向量；旧版本（元数据无 doc_id）用 title 兜底清理。"""
        if not self.enabled or self._store is None:
            return
        try:
            where = self._doc_where(user_id, doc_id)
            got = self._store.get(where=where)
            if got and got.get("ids"):
                self._store.delete(where=where)
            elif title:
                # 兼容旧数据：旧版向量 id 是 "user_id-title-i"、元数据没有 doc_id
                self._store.delete(where={"$and": [{"title": title}, {"user_id": int(user_id)}]})
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def retrieve(self, query: str, top_k: int = 3) -> list[str]:
        """语义检索，返回最相关的 top_k 段文本；失败或未启用时返回空列表。"""
        if not self.enabled:
            return []
        try:
            self._ensure()
            docs = self._store.similarity_search(query, k=top_k)
            return [d.page_content for d in docs]
        except Exception:
            logger.exception("RAG 检索失败，已降级返回空结果")
            return []

    def retrieve_with_meta(self, query: str, top_k: int = 3) -> list[tuple[str, str]]:
        """检索并返回 (标题, 内容) 列表，用于召回测试 / 调试。"""
        if not self.enabled:
            return []
        try:
            self._ensure()
            docs = self._store.similarity_search(query, k=top_k)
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
        for rank, (doc, _) in enumerate(vector_results):
            key = doc.page_content
            scores[key] = scores.get(key, 0) + 1.0 / (k + rank + 1)
            items[key] = (doc.metadata.get("title", ""), doc.page_content)
        for rank, (_, title, content) in enumerate(keyword_results):
            key = content
            scores[key] = scores.get(key, 0) + 1.0 / (k + rank + 1)
            items[key] = (title, content)
        ranked = sorted(scores.items(), key=lambda x: -x[1])
        return [items[key] for key, _ in ranked[:top_k]]

    def retrieve_hybrid(self, user_id: int, query: str, top_k: int = 3) -> list:
        """混合检索（向量 + 关键词，RRF 融合），返回 (标题, 内容) 列表。"""
        if not self.enabled:
            return []
        try:
            self._ensure()
            fetch_k = max(top_k * 3, 6)
            vector_results = self._store.similarity_search_with_score(query, k=fetch_k, filter={"user_id": user_id})
            all_docs = self._store.get(where={"user_id": user_id})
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
        """把一条记忆向量化存入记忆向量库。"""
        if not self.enabled:
            return
        try:
            self._ensure()
            key = self._memory_vector_id(user_id, memory_id, content)
            meta: dict = {"user_id": int(user_id)}
            if memory_id is not None:
                meta["memory_id"] = int(memory_id)
            self._memory_store.delete(ids=[key])
            self._memory_store.add_texts(texts=[content], metadatas=[meta], ids=[key])
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def delete_memory(self, user_id: int, content: str, memory_id: int | None = None):
        """从记忆向量库删除一条记忆（同时兼容清理旧版 id）。"""
        if not self.enabled or self._memory_store is None:
            return
        try:
            ids = [self._memory_vector_id(user_id, memory_id, content)]
            if memory_id is not None:
                ids.append(f"{int(user_id)}-{content}")   # 旧版 id，升级后顺手清掉
            self._memory_store.delete(ids=ids)
        except Exception:
            logger.exception("RAG 向量写入/删除失败，已跳过")

    def retrieve_memories(self, user_id: int, query: str, top_k: int = 3) -> list[str]:
        """语义检索记忆，返回最相关的 top_k 条记忆内容。"""
        if not self.enabled:
            return []
        try:
            self._ensure()
            docs = self._memory_store.similarity_search(query, k=top_k, filter={"user_id": user_id})
            return [d.page_content for d in docs]
        except Exception:
            logger.exception("RAG 检索失败，已降级返回空结果")
            return []


