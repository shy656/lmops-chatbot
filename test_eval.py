"""端到端 RAG 评测：检索 + 生成 + LLM-as-judge 打分。

- 正确性 correctness（1-5）：回答是否包含参考答案的关键信息、是否答对
- 忠实度 faithfulness（1-5）：回答是否只基于检索到的资料、有没有编造

使用临时数据库 + 临时向量库，自动种入 eval_data.py 的数据集，不碰真实 storage。
需要 .env 中配置 DEEPSEEK_API_KEY；未配置 ZHIPU_API_KEY 时自动退化为关键词检索。

用法：env\\Scripts\\python.exe test_eval.py
"""

import shutil
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv
from langchain_deepseek import ChatDeepSeek
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval_data import CASES, DOCS  # noqa: E402

load_dotenv()

EVAL_USER_ID = 900001


class JudgeResult(BaseModel):
    correctness: int = Field(description="正确性 1-5 分")
    faithfulness: int = Field(description="忠实度 1-5 分")
    reason: str = Field(description="简短理由")


def _judge(llm, question, answer, context, expected) -> JudgeResult:
    """LLM-as-judge：让一个 LLM 给回答打分。"""
    prompt = (
        "你是评测员，判断 AI 的回答质量，只输出打分。\n"
        f"问题：{question}\n"
        f"参考答案关键信息：{expected}\n"
        f"AI 回答：{answer}\n"
        f"依据资料：\n{context}\n\n"
        "打分（1-5 分整数）：\n"
        "- correctness（正确性）：回答是否包含参考答案的关键信息、是否答对\n"
        "- faithfulness（忠实度）：回答是否只基于依据资料、有没有编造资料里没有的东西\n"
    )
    return llm.with_structured_output(JudgeResult).invoke(prompt)


def main():
    from config.settings import Settings
    from internal.service import knowledge, storage
    import internal.service.rag_service as rag_mod
    from internal.service.rag_service import RagService

    tmp = Path(tempfile.mkdtemp(prefix="llmops_eval_"))
    storage.DB_PATH = tmp / "eval.db"
    rag_mod.CHROMA_DIR = tmp / "chroma"
    storage.init_db()

    settings = Settings()
    if not settings.deepseek_api_key:
        print("未配置 DEEPSEEK_API_KEY，无法运行端到端评测。")
        sys.exit(1)

    rag = RagService(settings)
    llm = ChatDeepSeek(
        model=settings.deepseek_model,
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
    )

    # 种入评测文档（临时库 + 临时向量库）
    for title, content in DOCS:
        doc_id = storage.add_document(EVAL_USER_ID, title, content)
        rag.add_document(EVAL_USER_ID, doc_id, title, content)

    docs = storage.get_documents(EVAL_USER_ID)
    total_c = total_f = 0
    print(f"数据集：{len(DOCS)} 篇文档 / {len(CASES)} 个问题\n")
    try:
        for question, _, expected in CASES:
            # 1. 检索：优先混合检索，不可用时降级关键词检索
            hits = rag.retrieve_hybrid(EVAL_USER_ID, question, top_k=3)
            if hits:
                context = "\n\n".join(f"【{t}】{c}" for t, c in hits)
            else:
                context = "\n\n".join(knowledge.retrieve(question, docs, top_k=3))
            # 2. 生成
            answer = llm.invoke([
                ("system", "根据下面的资料回答问题，只依据资料，不要编造：\n\n" + context),
                ("human", question),
            ]).content
            # 3. LLM-as-judge 打分
            v = _judge(llm, question, answer, context, expected)
            total_c += v.correctness
            total_f += v.faithfulness
            print(f"问「{question}」")
            print(f"  答：{answer}")
            print(f"  正确性 {v.correctness}/5 · 忠实度 {v.faithfulness}/5 —— {v.reason}\n")

        n = len(CASES)
        print(f"平均正确性：{total_c / n:.2f}/5   平均忠实度：{total_f / n:.2f}/5   （n={n}）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
