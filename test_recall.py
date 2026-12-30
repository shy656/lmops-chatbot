"""知识库召回测试：对比「纯向量」vs「混合检索」的召回命中率。

用法（在 llmops 目录运行）：
    env\\Scripts\\python.exe test_recall.py
"""

from config.settings import Settings
from internal.service.rag_service import RagService

# 测试集：(问题, 期望命中的文档标题关键字)
TEST_CASES = [
    ("数据结构参考哪本书？", "重邮"),
    ("复试程序设计考什么？", "重邮"),
    ("数据库原理用哪本教材？", "重邮"),
    ("软件工程加试的参考书？", "重邮"),
    ("802 考什么科目？", "重邮"),
    ("C语言程序设计是哪本书？", "重邮"),
    ("上班迟到早退会怎样？", "员工行为规范"),
    ("公司对保密有什么要求？", "员工行为规范"),
]


def eval_method(name, get_results):
    hit = 0
    misses = []
    for question, expected in TEST_CASES:
        titles = [t for t, _ in get_results(question)]
        ok = any(expected in t for t in titles)
        if ok:
            hit += 1
        else:
            misses.append(question)
    print(f"{name}: {hit}/{len(TEST_CASES)} = {hit/len(TEST_CASES)*100:.0f}%", end="")
    if misses:
        print(f"    未命中: {misses}")
    else:
        print()


def run():
    rag = RagService(Settings())
    print(f"共 {len(TEST_CASES)} 个测试问题：\n")
    eval_method("纯向量检索", lambda q: rag.retrieve_with_meta(q, top_k=3))
    eval_method("混合检索  ", lambda q: rag.retrieve_hybrid(1, q, top_k=3))


if __name__ == "__main__":
    run()
