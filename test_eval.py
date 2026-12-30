"""端到端 evals：检索 + 生成 + LLM-as-judge 打分。

对比 test_recall.py（只测检索召回），这个测「完整 RAG 回答质量」：
- 正确性 correctness：答对了吗
- 忠实度 faithfulness：有没有编造资料里没有的东西

用法：env\\Scripts\\python.exe test_eval.py
"""

import os

from dotenv import load_dotenv
from langchain_deepseek import ChatDeepSeek
from pydantic import BaseModel, Field

from config.settings import Settings
from internal.service import storage
from internal.service.rag_service import RagService

load_dotenv()

EVAL_USER_ID = 1

# 评测集：(问题, 参考答案关键信息)
TEST_CASES = [
    ("几点上班？", "9 点"),
    ("迟到一次扣多少钱？", "50 元"),
    ("每年有几天年假？", "15 天"),
    ("每月有没有餐补？", "有餐补"),
]

# 先种进知识库的测试文档
DOCS = [
    ("公司考勤制度", "员工每天上午 9 点上班，下午 18 点下班。迟到一次扣 50 元。"),
    ("公司福利制度", "员工每年有 15 天带薪年假。每月有 500 元餐补。"),
]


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
    rag = RagService(Settings())
    llm = ChatDeepSeek(
        model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
        api_key=os.getenv("DEEPSEEK_API_KEY"),
    )

    # 种入测试文档
    for title, content in DOCS:
        doc_id = storage.add_document(EVAL_USER_ID, title, content)
        rag.add_document(EVAL_USER_ID, doc_id, title, content)

    try:
        total_c = total_f = 0
        print(f"共 {len(TEST_CASES)} 个问题：\n")
        for question, expected in TEST_CASES:
            # 1. 检索
            hits = rag.retrieve_hybrid(EVAL_USER_ID, question, top_k=3)
            context = "\n\n".join(f"【{t}】{c}" for t, c in hits)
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

        n = len(TEST_CASES)
        print(f"平均正确性：{total_c/n:.1f}/5   平均忠实度：{total_f/n:.1f}/5")
    finally:
        # 清理测试文档
        for title, _ in DOCS:
            d = next((x for x in storage.get_documents(EVAL_USER_ID) if x["title"] == title), None)
            if d:
                storage.delete_document(d["id"], EVAL_USER_ID)
                rag.delete_document(EVAL_USER_ID, d["id"], title)


if __name__ == "__main__":
    main()
