"""知识库检索：文档切块 + 关键词重叠度打分，取最相关片段。

（不依赖 embedding 模型——DeepSeek 没有向量接口；用轻量关键词打分，够演示用。）
"""

import re


def _tokenize(text):
    """把文本切成特征集合：英文单词 + 中文单字 + 中文二元组。"""
    text = text.lower()
    words = re.findall(r"[a-z0-9]+", text)
    cjk = re.findall(r"[一-鿿]", text)
    bigrams = [cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1)]
    return set(words) | set(bigrams) | set(cjk)


def _chunk(text, size=200, overlap=30):
    """按固定字数切块，块之间带重叠，避免一句话被切断。"""
    chunks = []
    start = 0
    while start < len(text):
        chunk = text[start : start + size].strip()
        if chunk:
            chunks.append(chunk)
        if start + size >= len(text):
            break
        start += size - overlap
    return chunks


def retrieve(query, documents, top_k=3, max_chars=1200):
    """从文档列表中检索最相关片段。documents: [{'title', 'content'}]"""
    q_tokens = _tokenize(query)
    scored = []
    for doc in documents:
        for chunk in _chunk(doc["content"]):
            c_tokens = _tokenize(chunk)
            if not c_tokens:
                continue
            overlap = len(q_tokens & c_tokens)
            if overlap == 0:
                continue
            score = overlap / (len(c_tokens) ** 0.5)
            scored.append((score, doc["title"], chunk))

    scored.sort(key=lambda x: -x[0])
    results = []
    total = 0
    for score, title, chunk in scored[:top_k]:
        results.append(f"【{title}】\n{chunk}")
        total += len(chunk)
        if total > max_chars:
            break
    return results


def retrieve_memories(query, memories, top_k=5):
    """按关键词重叠度给记忆打分，返回最相关的 top_k 条内容字符串。"""
    q_tokens = _tokenize(query)
    scored = []
    for m in memories:
        tokens = _tokenize(m["content"])
        if not tokens:
            continue
        overlap = len(q_tokens & tokens)
        if overlap == 0:
            continue
        score = overlap / (len(tokens) ** 0.5)
        scored.append((score, m["content"]))
    scored.sort(key=lambda x: -x[0])
    return [c for _, c in scored[:top_k]]
