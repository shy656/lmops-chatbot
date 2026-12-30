"""Token 用量统计：从模型返回里提取用量、按配置价格估算费用、统一写入 token_usage 表。

覆盖范围：DeepSeek 文本模型调用（对话、后台记忆提取、可选的 LLM 内容审核）。
不包含：智谱 embedding 向量化调用（价格口径不同，暂未接入）。

用量写入失败只记日志，绝不影响聊天主流程。
"""

import logging

from langchain_core.callbacks import BaseCallbackHandler

from internal.service import storage

logger = logging.getLogger(__name__)

# 默认价格（元 / 百万 token）：DeepSeek V3 参考价，可通过环境变量覆盖
DEFAULT_INPUT_PRICE = 2.0        # 输入（缓存未命中）
DEFAULT_CACHE_INPUT_PRICE = 0.5  # 输入（缓存命中）
DEFAULT_OUTPUT_PRICE = 8.0       # 输出


def _from_token_usage(tu: dict) -> dict:
    """从 OpenAI 风格 token_usage 字典提取统一结构。"""
    prompt = int(tu.get("prompt_tokens") or tu.get("input_tokens") or 0)
    completion = int(tu.get("completion_tokens") or tu.get("output_tokens") or 0)
    cached = int(tu.get("prompt_cache_hit_tokens") or 0)
    if not cached:
        details = tu.get("prompt_tokens_details") or {}
        cached = int(details.get("cached_tokens") or 0)
    return {"prompt_tokens": prompt, "completion_tokens": completion, "cached_tokens": cached}


def usage_from_message(msg) -> dict | None:
    """从 LangChain 的 AIMessage / AIMessageChunk 提取 token 用量；取不到返回 None。"""
    um = getattr(msg, "usage_metadata", None)
    if um:
        details = um.get("input_token_details") or {}
        return {
            "prompt_tokens": int(um.get("input_tokens") or 0),
            "completion_tokens": int(um.get("output_tokens") or 0),
            "cached_tokens": int(details.get("cache_read") or 0),
        }
    rm = getattr(msg, "response_metadata", None) or {}
    tu = rm.get("token_usage") or {}
    if tu:
        return _from_token_usage(tu)
    return None


class UsageCollector(BaseCallbackHandler):
    """回调收集器：适用于拿不到返回消息的场景（如 with_structured_output、流式回调）。"""

    def __init__(self):
        self.entries: list[dict] = []

    def on_llm_end(self, response, **kwargs):
        try:
            found = False
            for gens in getattr(response, "generations", None) or []:
                for gen in gens:
                    msg = getattr(gen, "message", None)
                    u = usage_from_message(msg) if msg is not None else None
                    if u:
                        self.entries.append(u)
                        found = True
            if not found:
                tu = (getattr(response, "llm_output", None) or {}).get("token_usage") or {}
                if tu:
                    self.entries.append(_from_token_usage(tu))
        except Exception:
            logger.debug("提取 LLM 用量失败", exc_info=True)


def summarize(entries: list[dict] | None) -> dict:
    """把一次请求内多次模型调用的用量累加起来。"""
    prompt = completion = cached = 0
    for e in entries or []:
        prompt += int(e.get("prompt_tokens") or 0)
        completion += int(e.get("completion_tokens") or 0)
        cached += int(e.get("cached_tokens") or 0)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cached_tokens": cached,
        "total_tokens": prompt + completion,
    }


def estimate_cost(settings, prompt_tokens: int, completion_tokens: int, cached_tokens: int) -> float:
    """按配置价格估算费用（元）。缓存命中部分按缓存价，其余输入按未命中价。"""
    price_in = float(getattr(settings, "deepseek_price_input_per_m", DEFAULT_INPUT_PRICE))
    price_cache = float(getattr(settings, "deepseek_price_cache_input_per_m", DEFAULT_CACHE_INPUT_PRICE))
    price_out = float(getattr(settings, "deepseek_price_output_per_m", DEFAULT_OUTPUT_PRICE))
    cached = min(max(int(cached_tokens), 0), max(int(prompt_tokens), 0))
    uncached = max(int(prompt_tokens) - cached, 0)
    cost = (uncached * price_in + cached * price_cache + max(int(completion_tokens), 0) * price_out) / 1_000_000
    return round(cost, 6)


def price_info(settings) -> dict:
    """返回给前端展示的价格口径，方便用户理解成本估算依据。"""
    return {
        "currency": "CNY",
        "unit": "元 / 百万 token",
        "input_per_m": float(getattr(settings, "deepseek_price_input_per_m", DEFAULT_INPUT_PRICE)),
        "cache_input_per_m": float(getattr(settings, "deepseek_price_cache_input_per_m", DEFAULT_CACHE_INPUT_PRICE)),
        "output_per_m": float(getattr(settings, "deepseek_price_output_per_m", DEFAULT_OUTPUT_PRICE)),
    }


def record_usage(settings, user_id, session_id, entries, kind: str = "chat", model: str | None = None):
    """汇总并写入一条 token_usage 记录；没有用量时跳过，失败只记日志。"""
    try:
        s = summarize(entries)
        if s["prompt_tokens"] == 0 and s["completion_tokens"] == 0:
            return
        cost = estimate_cost(settings, s["prompt_tokens"], s["completion_tokens"], s["cached_tokens"])
        storage.add_token_usage(
            user_id=user_id,
            session_id=session_id,
            kind=kind,
            model=model or getattr(settings, "deepseek_model", "") or "",
            prompt_tokens=s["prompt_tokens"],
            completion_tokens=s["completion_tokens"],
            cached_tokens=s["cached_tokens"],
            total_tokens=s["total_tokens"],
            cost=cost,
        )
        logger.info(
            "token 用量已记录：user=%s kind=%s prompt=%s completion=%s cached=%s cost=%.6f 元",
            user_id, kind, s["prompt_tokens"], s["completion_tokens"], s["cached_tokens"], cost,
        )
    except Exception:
        logger.exception("写入 token 用量失败（user_id=%s, kind=%s）", user_id, kind)
