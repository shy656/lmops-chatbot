"""RAG 检索评测：对比「关键词检索」vs「纯向量检索」vs「混合检索（RRF）」的召回效果。

指标：
- Recall@3：top-3 里有没有命中期望文档
- MRR@3：第一个命中结果排名的倒数均值（越接近 1 越好）

使用临时数据库 + 临时向量库，自动种入 eval_data.py 的数据集，不碰真实 storage。
需要 .env 中配置 ZHIPU_API_KEY（否则向量/混合方法无法运行）。

用法：
    env\\Scripts\\python.exe test_recall.py
"""

import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval_data import CASES, DOCS  # noqa: E402

EVAL_USER_ID = 900001
TOP_K = 3


def bootstrap():
    """把存储切到临时目录并种入评测数据，返回 (rag, storage, knowledge)。"""
    from config.settings import Settings
    from internal.service import knowledge, storage
    import internal.service.rag_service as rag_mod
    from internal.service.rag_service import RagService

    tmp = Path(tempfile.mkdtemp(prefix="llmops_recall_"))
    storage.DB_PATH = tmp / "eval.db"
    rag_mod.CHROMA_DIR = tmp / "chroma"
    storage.init_db()

    rag = RagService(Settings())
    if not rag.enabled:
        print("未配置 ZHIPU_API_KEY，无法评测向量检索；请先在 .env 中配置后重试。")
        sys.exit(1)

    for title, content in DOCS:
        doc_id = storage.add_document(EVAL_USER_ID, title, content)
        rag.add_document(EVAL_USER_ID, doc_id, title, content)
    return rag, storage, knowledge, tmp


def _score(get_titles):
    """返回 (recall@k, mrr@k, misses)。"""
    hit = 0
    rr_sum = 0.0
    misses = []
    for question, expected_title, _ in CASES:
        titles = get_titles(question)
        rank = next((i + 1 for i, t in enumerate(titles) if expected_title in t), None)
        if rank:
            hit += 1
            rr_sum += 1.0 / rank
        else:
            misses.append(question)
    n = len(CASES)
    return hit / n, rr_sum / n, misses


def report(name, recall, mrr, misses):
    line = f"{name:<10} Recall@{TOP_K} = {recall * 100:5.1f}%   MRR@{TOP_K} = {mrr:.3f}"
    print(line)
    if misses:
        print(f"{'':<10} 未命中: {misses}")


def run():
    rag, storage, knowledge, tmp = bootstrap()
    try:
        docs = storage.get_documents(EVAL_USER_ID)
        print(f"数据集：{len(DOCS)} 篇文档 / {len(CASES)} 个问题（top_k={TOP_K}）\n")

        # 1) 关键词检索：knowledge.retrieve 返回「【标题】\n片段」
        def keyword_titles(q):
            return [re.match(r"【(.+?)】", r).group(1) for r in knowledge.retrieve(q, docs, top_k=TOP_K)]

        # 2) 纯向量检索
        def vector_titles(q):
            return [t for t, _ in rag.retrieve_with_meta(q, top_k=TOP_K)]

        # 3) 混合检索
        def hybrid_titles(q):
            return [t for t, _ in rag.retrieve_hybrid(EVAL_USER_ID, q, top_k=TOP_K)]

        for name, fn in (("关键词检索", keyword_titles), ("纯向量检索", vector_titles), ("混合检索", hybrid_titles)):
            recall, mrr, misses = _score(fn)
            report(name, recall, mrr, misses)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    run()
