"""聊天服务：DeepSeek（LangChain）+ 长期记忆 + 知识库 + 插件工具（LangGraph 全流程）。

整个对话流程是一张 LangGraph 图：
    START → prepare（检索记忆/知识库 + 组装）→ model ⇄ tools（ReAct 循环）→ save（存+记忆）→ END
"""

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Annotated, Iterator, TypedDict

from injector import inject
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_deepseek import ChatDeepSeek
from langgraph.graph import START, END, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from config.settings import Settings
from internal.schema import ChatResponse
from internal.service import knowledge, plugin_catalog, plugins, storage
from internal.service.mcp_tools import McpToolProvider
from internal.service.rag_service import RagService
from internal.service.usage import UsageCollector, record_usage, usage_from_message

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    """读取整数环境变量，非法时回退默认值。"""
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


# 上下文裁剪：最多带入的历史消息条数 / 历史总字符预算（超出则只保留最近的）
MAX_HISTORY_MESSAGES = _env_int("MAX_HISTORY_MESSAGES", 40)
MAX_HISTORY_CHARS = _env_int("MAX_HISTORY_CHARS", 12000, minimum=500)
# 单次对话最多允许的「模型请求工具并执行」轮数，超过后强制模型直接作答
MAX_TOOL_ROUNDS = _env_int("MAX_TOOL_ROUNDS", 4)


def _trim_history(history: list[dict]) -> list[dict]:
    """上下文裁剪：从最新往前保留，受条数与字符预算限制；并去掉开头孤立的助手消息。"""
    kept: list[dict] = []
    total_chars = 0
    for m in reversed(history):
        content = m.get("content") or ""
        if kept and (
            len(kept) >= MAX_HISTORY_MESSAGES or total_chars + len(content) > MAX_HISTORY_CHARS
        ):
            break
        kept.append(m)
        total_chars += len(content)
    kept.reverse()
    while kept and kept[0].get("role") != "user":
        kept.pop(0)
    return kept


# LangGraph 状态：整个流程的数据都在这里流转
class ChatState(TypedDict):
    user_id: int
    session_id: int | None
    user_message: str
    system: str | None
    started_at: float
    messages: Annotated[list, add_messages]


# 记忆提取的结构化输出 schema
class MemoryExtraction(BaseModel):
    facts: list[str] = Field(description="提取到的关于用户的长期稳定事实，每条以「用户」开头、一句简短中文；没有就返回空列表")


_MEMORY_PROMPT = ChatPromptTemplate.from_messages([
    ("system",
     "你是记忆提取助手，负责从对话里提炼「关于用户本人的、长期稳定的个人信息」，用于长期记忆。\n\n"
     "【只提取这些】用户明确说出或透露的：姓名/身份/职业、长期爱好与习惯、长期目标计划、稳定的个人背景（学校/公司/城市等）。\n\n"
     "【严格不要提取】\n"
     "1. 用户对某个话题的一次性提问——「介绍一下人工智能」只是提问，不代表他对 AI 感兴趣，不要记「用户对 AI 感兴趣」\n"
     "2. 当前对话本身的内容\n"
     "3. 你的推测或解读——只记用户「明说」的，不要反推他的兴趣、性格\n"
     "4. 临时情绪、一次性需求\n\n"
     "【格式】每条事实一句简短中文，以「用户」开头。确实没有值得长期记住的信息时，返回空列表 []。\n\n"
     "【示例】\n"
     "对话：用户「我叫小明，喜欢打篮球」\n"
     "→ [\"用户叫小明\", \"用户喜欢打篮球\"]\n\n"
     "对话：用户「介绍一下人工智能」\n"
     "→ []（只是提问，不提取）"),
    ("human", "{conversation}"),
])


@inject
@dataclass
class ChatService:
    """聊天业务逻辑层：整个流程是一张 LangGraph 图。"""

    llm: ChatDeepSeek
    settings: Settings
    rag_service: RagService
    mcp_tools: McpToolProvider

    # ---------- 对外接口 ----------
    def chat(self, user_id: int, message: str, session_id: int | None = None, system: str | None = None) -> ChatResponse:
        """非流式对话。"""
        self._ensure_key()
        trace: list[str] = []
        usage: list[dict] = []
        started_at = time.time()
        try:
            result = self._build_graph(trace, usage).invoke({
                "user_id": user_id,
                "session_id": session_id,
                "user_message": message,
                "system": system,
                "started_at": started_at,
                "messages": [],
            })
        except Exception as e:
            # 失败请求也记录已产生的用量与审计（即使没调用工具也记审计，便于排查）
            record_usage(self.settings, user_id, session_id, usage, "chat", getattr(self.settings, "deepseek_model", ""))
            self._record_failed_audit(user_id, session_id, message, trace, started_at, e)
            raise
        reply = result["messages"][-1].content or ""
        return ChatResponse(reply=reply, model=getattr(self.settings, "deepseek_model", ""))

    def chat_stream(self, user_id: int, message: str, session_id: int | None = None, system: str | None = None) -> Iterator[str]:
        """流式对话（真 token 流式，用图的 stream_mode='messages'）。"""
        self._ensure_key()
        trace: list[str] = []
        usage: list[dict] = []
        started_at = time.time()
        graph = self._build_graph(trace, usage)
        try:
            for msg_chunk, metadata in graph.stream(
                {"user_id": user_id, "session_id": session_id, "user_message": message, "system": system, "started_at": started_at, "messages": []},
                stream_mode="messages",
            ):
                # 只流式输出「模型节点」的文本增量，跳过 prepare 的上下文和工具结果
                if metadata.get("langgraph_node") == "model":
                    delta = getattr(msg_chunk, "content", "") or ""
                    if delta:
                        yield delta
        except GeneratorExit:
            # 客户端中途断开：已产生的 token 仍要计入统计
            record_usage(self.settings, user_id, session_id, usage, "chat", getattr(self.settings, "deepseek_model", ""))
            raise
        except Exception as e:
            record_usage(self.settings, user_id, session_id, usage, "chat", getattr(self.settings, "deepseek_model", ""))
            self._record_failed_audit(user_id, session_id, message, trace, started_at, e)
            raise

    # ---------- 建图：prepare → model ⇄ tools → save ----------
    def _build_graph(self, trace: list[str] | None = None, usage: list[dict] | None = None):
        tools = self._enabled_tools()
        temperature = self._float_setting("temperature", 0.7)
        max_tokens = self._int_setting("max_tokens", getattr(self.settings, "deepseek_max_tokens", 2048))
        # 注意顺序：bind_tools 会返回新的绑定对象，之前 bind 的参数不会带过去，
        # 所以必须先 bind_tools，再在最外层 bind temperature/max_tokens
        base = self.llm.bind(temperature=temperature, max_tokens=max_tokens)
        llm_with_tools = (
            self.llm.bind_tools(tools).bind(temperature=temperature, max_tokens=max_tokens)
            if tools
            else base
        )
        tool_map = {t.name: t for t in tools}

        def count_tool_rounds(messages) -> int:
            """已请求工具的次数（每条带 tool_calls 的 AIMessage 算一轮）。"""
            return sum(1 for m in messages if getattr(m, "tool_calls", None))

        def prepare_node(state: ChatState):
            """准备节点：检索记忆 + 知识库 + 历史 → 组装 messages。"""
            return {"messages": self._build_messages(state["user_id"], state["user_message"], state["session_id"], state["system"])}

        def model_node(state: ChatState):
            """模型节点：调 LLM；达到工具轮数上限后不再绑定工具，强制直接作答。"""
            rounds_used = count_tool_rounds(state["messages"])
            if tools and rounds_used >= MAX_TOOL_ROUNDS:
                msgs = list(state["messages"]) + [
                    HumanMessage(content="（系统提示：工具调用次数已达上限，请基于以上已获得的工具结果直接回答用户，不要再调用工具。）")
                ]
                msg = base.invoke(msgs)
            else:
                msg = llm_with_tools.invoke(state["messages"])
            # 记录模型请求过的工具（失败审计用；成功审计从 messages 汇总）
            if trace is not None and getattr(msg, "tool_calls", None):
                trace.extend(tc["name"] for tc in msg.tool_calls)
            # 记录本次模型调用的 token 用量（ReAct 多轮会累加多条）
            if usage is not None:
                u = usage_from_message(msg)
                if u:
                    usage.append(u)
            return {"messages": [msg]}

        def tools_node(state: ChatState):
            """工具节点：执行模型要调的工具；单个工具失败/不存在都转成错误文本回传，不中断请求。"""
            last = state["messages"][-1]
            results = []
            for tc in last.tool_calls:
                name = tc.get("name", "")
                tool = tool_map.get(name)
                if tool is None:
                    results.append(ToolMessage(
                        content=f"工具 {name} 不存在或未启用，请改用其他方式回答。",
                        tool_call_id=tc["id"],
                    ))
                    continue
                try:
                    output = tool.invoke(tc.get("args") or {})
                    content = output if isinstance(output, str) else str(output)
                except Exception as e:
                    logger.exception("工具 %s 执行失败", name)
                    content = f"工具 {name} 执行失败：{e}"
                results.append(ToolMessage(content=content, tool_call_id=tc["id"]))
            return {"messages": results}

        def should_continue(state: ChatState):
            """条件路由：还有工具要调就走 tools，否则走 save。"""
            last = state["messages"][-1]
            if not getattr(last, "tool_calls", None):
                return "save"
            # 兜底：超过上限（正常情况下 model_node 已不再绑定工具）也强制进入保存，避免死循环
            if count_tool_rounds(state["messages"]) > MAX_TOOL_ROUNDS:
                return "save"
            return "tools"

        def save_node(state: ChatState):
            """保存节点：记 token 用量 + 存消息 + 后台提取记忆 + 记审计日志。"""
            self._save(state, usage)
            return {}

        g = StateGraph(ChatState)
        g.add_node("prepare", prepare_node)
        g.add_node("model", model_node)
        g.add_node("save", save_node)
        g.add_edge(START, "prepare")
        g.add_edge("prepare", "model")
        if tools:
            g.add_node("tools", tools_node)
            g.add_conditional_edges("model", should_continue, {"tools": "tools", "save": "save"})
            g.add_edge("tools", "model")   # ReAct 循环回边
        else:
            g.add_edge("model", "save")
        g.add_edge("save", END)
        return g.compile()

    # ---------- 消息组装（prepare 节点用）----------
    def _build_messages(self, user_id: int, message: str, session_id: int | None, system: str | None) -> list:
        parts = []
        cfg_prompt = storage.get_setting("system_prompt", "").strip()
        if cfg_prompt:
            parts.append(cfg_prompt)
        if system:
            parts.append(system)

        tools = self._enabled_tools()
        if tools:
            tool_names = "、".join(t.name for t in tools)
            parts.append(
                f"你有以下工具可用：{tool_names}。"
                "当用户的问题需要实时数据（如当前时间、日期）或精确计算时，"
                "务必调用相应工具获取真实结果，不要凭记忆或猜测回答。"
            )

        relevant = self.rag_service.retrieve_memories(user_id, message)
        if not relevant:
            # 向量检索不可用/没命中时，降级为关键词匹配长期记忆
            relevant = knowledge.retrieve_memories(message, storage.list_memories(user_id))
        if relevant:
            parts.append(
                "以下是你的长期记忆（关于用户的信息，可能来自更早的对话）：\n"
                + "\n".join("- " + m for m in relevant)
                + "\n当用户问及这些信息时，直接基于记忆回答，不要说「我没有记忆」或「我记不住」。"
            )

        hits = self.rag_service.retrieve_hybrid(user_id, message)
        if hits:
            parts.append("以下是知识库中与问题相关的资料，回答时请优先参考：\n" + "\n\n".join(f"【{t}】\n{c}" for t, c in hits))
        else:
            # 语义检索不可用/没命中时，降级为关键词检索（知识库文档切片打分）
            keyword_hits = knowledge.retrieve(message, storage.get_documents(user_id))
            if keyword_hits:
                parts.append("以下是知识库中与问题相关的资料，回答时请优先参考：\n" + "\n\n".join(keyword_hits))

        messages = []
        if parts:
            messages.append(SystemMessage(content="\n\n".join(parts)))
        if session_id and storage.owns_conversation(session_id, user_id):
            # 只取最近一段历史，并按条数/字符预算裁剪，避免长会话撑爆上下文
            history = storage.get_messages(session_id, limit=MAX_HISTORY_MESSAGES + 2)
            for m in _trim_history(history):
                content = m["content"]
                if m["role"] == "user":
                    messages.append(HumanMessage(content=content))
                else:
                    messages.append(AIMessage(content=content))
        messages.append(HumanMessage(content=message))
        return messages

    # ---------- 插件中心 ----------
    def _enabled_tools(self) -> list:
        """加载已启用的插件：查 DB → 查目录 → 工厂实例化。"""
        tools = []
        for p in storage.list_plugins():
            if not p["enabled"]:
                continue
            item = plugin_catalog.get_catalog_item(p["name"])
            if not item:
                continue
            config = {}
            if p.get("config"):
                try:
                    config = json.loads(p["config"])
                except (json.JSONDecodeError, TypeError):
                    config = {}
            try:
                tools.append(plugins.create_plugin(item, config))
            except Exception:
                logger.exception("创建插件工具失败: %s", p["name"])
        # MCP 工具（外部接的 filesystem 等）
        try:
            tools.extend(self.mcp_tools.get_tools())
        except Exception:
            logger.exception("加载 MCP 工具失败")
        return tools

    # ---------- 保存 + 记忆提取（save 节点用）----------
    def _save(self, state: ChatState, usage: list[dict] | None = None):
        # 用量与审计都先记：无论是否带 session_id，token 消耗和工具调用都要留痕
        record_usage(self.settings, state["user_id"], state["session_id"], usage, "chat", getattr(self.settings, "deepseek_model", ""))
        self._record_audit(state)
        session_id = state["session_id"]
        if not session_id or not storage.owns_conversation(session_id, state["user_id"]):
            return
        user_id = state["user_id"]
        user_msg = state["user_message"]
        reply = state["messages"][-1].content or ""
        storage.add_message(session_id, "user", user_msg)
        storage.add_message(session_id, "assistant", reply)
        if len(storage.get_messages(session_id)) <= 2:
            storage.set_conversation_title(session_id, user_msg[:20])
        if storage.get_setting("auto_memory", "1") == "1":
            text = f"用户：{user_msg}\n助手：{reply}"
            threading.Thread(target=self._extract_memories, args=(user_id, text), daemon=True).start()

    def _record_audit(self, state: ChatState):
        """记审计日志：只在本次对话调用了工具时记录，纯对话不记。失败不影响主流程。"""
        try:
            tool_names = []
            for m in state["messages"]:
                if hasattr(m, "tool_calls") and m.tool_calls:
                    tool_names.extend(tc["name"] for tc in m.tool_calls)
            if not tool_names:
                return
            started = state.get("started_at", time.time())
            latency = int((time.time() - started) * 1000)
            storage.add_audit_log(
                user_id=state["user_id"],
                session_id=state["session_id"],
                user_input=state["user_message"],
                final_output=state["messages"][-1].content or "",
                tool_calls=tool_names,
                latency_ms=latency,
                status="success",
            )
        except Exception:
            logger.exception("写入审计日志失败（user_id=%s）", state.get("user_id"))

    def _record_failed_audit(self, user_id, session_id, user_input, tool_names, started_at, error):
        """失败请求审计：无论是否调用工具都记录，status=error，final_output 存错误信息。"""
        try:
            latency = int((time.time() - started_at) * 1000)
            storage.add_audit_log(
                user_id=user_id,
                session_id=session_id,
                user_input=user_input,
                final_output=f"错误: {error}",
                tool_calls=list(tool_names or []),
                latency_ms=latency,
                status="error",
            )
        except Exception:
            logger.exception("写入失败审计日志失败（user_id=%s）", user_id)

    def _extract_memories(self, user_id: int, conversation_text: str):
        """从对话中提取长期事实并写入记忆（后台线程执行，失败不影响主流程）。"""
        collector = UsageCollector()
        try:
            chain = _MEMORY_PROMPT | self.llm.with_structured_output(MemoryExtraction)
            result = chain.invoke({"conversation": conversation_text}, config={"callbacks": [collector]})
            for fact in result.facts:
                fact = (fact or "").strip()
                if fact:
                    mem_id = storage.upsert_memory(user_id, fact)
                    self.rag_service.add_memory(user_id, fact, mem_id)
        except Exception:
            logger.exception("提取长期记忆失败（user_id=%s）", user_id)
        finally:
            # 后台记忆提取也是真实的模型调用，计入 token 用量（kind=memory）
            record_usage(self.settings, user_id, None, collector.entries, "memory", getattr(self.settings, "deepseek_model", ""))

    @staticmethod
    def _float_setting(key: str, default: float) -> float:
        try:
            return float(storage.get_setting(key, str(default)))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _int_setting(key: str, default: int) -> int:
        try:
            return int(storage.get_setting(key, str(default)))
        except (TypeError, ValueError):
            return default

    def _ensure_key(self):
        if not self.settings.deepseek_api_key:
            raise RuntimeError("未配置 DEEPSEEK_API_KEY，请在项目根目录 .env 中填写后重启服务")
