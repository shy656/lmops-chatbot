"""第一批修复的回归冒烟测试（不连真实 LLM / embedding / MCP，不污染真实数据库）。

用法（在 llmops 目录下）：
    env\\Scripts\\python.exe test_smoke.py

覆盖：
- 首页 / 静态资源免鉴权
- 未登录 401；/config 仅管理员可访问
- 会话越权（删除 / 读取 / 带他人 session_id 聊天）
- 文件上传：扩展名白名单、独立目录 + uuid 文件名、同名不覆盖、删除清理、10MB 限制
- 审计日志：/audit-logs 仅管理员、按用户筛选、分页与参数校验、/audit-logs/me 只看自己
- 审计记录条件：仅调用工具或请求失败才记录；删除规则（用户软删仅自己不可见、管理员硬删）
- 保留策略：按天数清理、按条数上限清理、0=关闭、普通用户不可触发清理、后台清理器可运行
- 第二批：请求参数校验、max_tokens 绑定、上下文裁剪、工具异常/未知工具隔离、工具轮数上限
"""

import io
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# 用临时数据库，避免影响真实 storage/llmops.db
tmp_dir = Path(tempfile.mkdtemp(prefix="llmops_smoke_"))
from internal.service import storage

storage.DB_PATH = tmp_dir / "test.db"

# 跳过 MCP 启动（避免 npx 联网）和 embedding 网络调用
from internal.service.mcp_tools import McpToolProvider

McpToolProvider.start = lambda self: None
from internal.service.rag_service import RagService

RagService.add_document = lambda self, *a, **k: None
RagService.delete_document = lambda self, *a, **k: None
RagService.update_document = lambda self, *a, **k: None

import app.http.app as appmod  # noqa: E402  （必须在 patch 之后导入，触发建表）

app = appmod.app
client = app.test_client()

passed = 0


def check(name, cond, extra=""):
    global passed
    if not cond:
        print(f"[FAIL] {name}" + (f" -> {extra}" if extra != "" else ""))
        raise SystemExit(1)
    passed += 1
    print(f"[PASS] {name}")


def register(username, password="abc1234567"):
    return client.post("/auth/register", json={"username": username, "password": password})


def login(username, password="abc1234567"):
    resp = client.post("/auth/login", json={"username": username, "password": password})
    return resp.get_json()["token"]


# ---------- 1. 首页 / 静态资源 ----------
check("GET / 返回 200", client.get("/").status_code == 200)
check("GET /static/style.css 免鉴权 200", client.get("/static/style.css").status_code == 200)
check("GET /static/app.js 免鉴权 200", client.get("/static/app.js").status_code == 200)
check("未登录访问 /conversations 返回 401", client.get("/conversations").status_code == 401)

# ---------- 2. 注册 / 登录 & /config 权限 ----------
r = register("alice")
check("注册 alice 201", r.status_code == 201, r.get_json())
alice_id = r.get_json()["id"]
r = register("bob")
check("注册 bob 201", r.status_code == 201, r.get_json())
bob_id = r.get_json()["id"]

ha = {"Authorization": "Bearer " + login("alice")}
hb = {"Authorization": "Bearer " + login("bob")}

check("普通用户 GET /config 403", client.get("/config", headers=hb).status_code == 403)
check("普通用户 PUT /config 403", client.put("/config", headers=hb, json={"temperature": 1.5}).status_code == 403)
check("管理员 GET /config 200", client.get("/config", headers=ha).status_code == 200)

# ---------- 3. 会话越权 ----------
r = client.post("/conversations", headers=ha)
check("alice 创建会话 200", r.status_code == 200, r.get_json())
cid = r.get_json()["id"]
storage.add_message(cid, "user", "alice 的私密消息")
storage.add_message(cid, "assistant", "alice 的回复")

check("bob 删 alice 会话 404", client.delete(f"/conversations/{cid}", headers=hb).status_code == 404)
check("越权删除失败后 alice 消息仍在", len(storage.get_messages(cid)) == 2)
check("bob 读 alice 会话 404", client.get(f"/conversations/{cid}", headers=hb).status_code == 404)
check("bob 用 alice 的 session_id 调 /chat 404",
      client.post("/chat", headers=hb, json={"message": "hi", "session_id": cid}).status_code == 404)
check("bob 用 alice 的 session_id 调 /chat/stream 404",
      client.post("/chat/stream", headers=hb, json={"message": "hi", "session_id": cid}).status_code == 404)
check("alice 删自己的会话 200", client.delete(f"/conversations/{cid}", headers=ha).status_code == 200)
check("会话删除后消息清空", len(storage.get_messages(cid)) == 0)
check("重复删除返回 404", client.delete(f"/conversations/{cid}", headers=ha).status_code == 404)

# ---------- 4. 文件上传限制与清理 ----------
r = client.post("/documents/upload", headers=hb,
                data={"file": (io.BytesIO(b"hello"), "evil.exe")},
                content_type="multipart/form-data")
check("上传 .exe 被拒 400", r.status_code == 400, r.get_json())

r = client.post("/documents/upload", headers=hb,
                data={"file": (io.BytesIO("测试内容：公司年假 15 天".encode("utf-8")), "note.txt")},
                content_type="multipart/form-data")
check("上传 .txt 成功 200", r.status_code == 200, r.get_json())
doc_id = r.get_json()["id"]
doc = storage.get_document(doc_id, bob_id)
fp = Path(doc["file_path"])
check("文件落在 uploads/<user_id>/ 且用 uuid 命名",
      fp.exists() and fp.parent.name == str(bob_id) and fp.name != "note.txt", str(fp))
check("alice 读 bob 的文档 404", client.get(f"/documents/{doc_id}", headers=ha).status_code == 404)
check("bob 删文档 200", client.delete(f"/documents/{doc_id}", headers=hb).status_code == 200)
check("删除文档后物理文件被清理", not fp.exists())

f1 = client.post("/documents/upload", headers=hb,
                 data={"file": (io.BytesIO(b"doc one"), "same.txt")},
                 content_type="multipart/form-data").get_json()
f2 = client.post("/documents/upload", headers=hb,
                 data={"file": (io.BytesIO(b"doc two"), "same.txt")},
                 content_type="multipart/form-data").get_json()
p1 = Path(storage.get_document(f1["id"], bob_id)["file_path"])
p2 = Path(storage.get_document(f2["id"], bob_id)["file_path"])
check("同名上传不互相覆盖", p1.exists() and p2.exists() and p1 != p2)
for d in (f1["id"], f2["id"]):
    client.delete(f"/documents/{d}", headers=hb)
check("同名上传的两个物理文件都被清理", not p1.exists() and not p2.exists())

r = client.post("/documents/upload", headers=hb,
                data={"file": (io.BytesIO(b"a" * (11 * 1024 * 1024)), "big.txt")},
                content_type="multipart/form-data")
check("超 10MB 上传返回 413 且是 JSON",
      r.status_code == 413 and r.is_json and "error" in r.get_json(), (r.status_code, r.data[:80]))

# ---------- 5. 审计日志：管理员可按用户筛选/分页，普通用户只能看自己的 ----------
storage.add_audit_log(alice_id, None, "alice 的问题", "alice 的回答", ["calculator"], 100, "success")
storage.add_audit_log(bob_id, None, "bob 的问题", "bob 的回答", [], 200, "success")
storage.add_audit_log(bob_id, None, "bob 的第二个问题", "bob 的回答2", [], 300, "success")

check("普通用户访问 /audit-logs 403",
      client.get("/audit-logs", headers=hb).status_code == 403)
check("普通用户带 user_id 访问 /audit-logs 仍 403",
      client.get(f"/audit-logs?user_id={alice_id}", headers=hb).status_code == 403)

r = client.get("/audit-logs/me", headers=hb)
data = r.get_json()
check("普通用户 /audit-logs/me 只返回自己的记录",
      r.status_code == 200 and data["total"] == 2 and all(x["user_id"] == bob_id for x in data["items"]),
      data)
check("/audit-logs/me 支持分页",
      client.get("/audit-logs/me?limit=1&offset=1", headers=hb).get_json()["items"][0]["user_input"]
      == "bob 的问题")

r = client.get("/audit-logs", headers=ha)
check("管理员默认看到全部用户日志", r.status_code == 200 and r.get_json()["total"] == 3, r.get_json())

r = client.get(f"/audit-logs?user_id={alice_id}", headers=ha)
data = r.get_json()
check("管理员按 user_id 筛选",
      r.status_code == 200 and data["total"] == 1 and data["items"][0]["user_input"] == "alice 的问题",
      data)

first = client.get("/audit-logs?limit=1&offset=0", headers=ha).get_json()
second = client.get("/audit-logs?limit=1&offset=1", headers=ha).get_json()
check("管理员分页 limit=1 / offset=0 与 offset=1 结果不同且 total 保持 3",
      len(first["items"]) == 1 and len(second["items"]) == 1
      and first["total"] == 3 and first["items"][0]["id"] != second["items"][0]["id"],
      (first, second))

check("非法 limit 返回 400",
      client.get("/audit-logs?limit=0", headers=ha).status_code == 400)
check("非整数 offset 返回 400",
      client.get("/audit-logs?offset=abc", headers=ha).status_code == 400)
check("非法 user_id 返回 400",
      client.get("/audit-logs?user_id=abc", headers=ha).status_code == 400)
check("管理员也能用 /audit-logs/me 看自己的记录",
      client.get("/audit-logs/me", headers=ha).get_json()["total"] == 1)

# ---------- 6. 审计保留策略与定期清理 ----------
check("普通用户不能触发清理 403",
      client.post("/audit-logs/cleanup", headers=hb).status_code == 403)

cfg = client.get("/config", headers=ha).get_json()
check("默认保留策略 30 天 / 5000 条",
      cfg["audit_retention_days"] == 30 and cfg["audit_max_rows"] == 5000, cfg)

# 原子校验：一项合法 + 一项非法，整次不生效
r = client.put("/config", headers=ha, json={"audit_max_rows": 2, "temperature": 99})
check("配置含非法字段时返回 400", r.status_code == 400, r.get_json())
check("校验失败不会部分写入",
      client.get("/config", headers=ha).get_json()["audit_max_rows"] == 5000)
r = client.put("/config", headers=ha, json={"audit_retention_days": -1})
check("audit_retention_days 越界返回 400", r.status_code == 400, r.get_json())

# 按天数清理：造一条 40 天前的日志，默认 30 天策略应删掉它
with storage.db() as conn:
    conn.execute(
        "INSERT INTO audit_logs (user_id, session_id, user_input, final_output, tool_calls, latency_ms, status, created_at) "
        "VALUES (?, NULL, ?, ?, '[]', 10, 'success', datetime('now','localtime','-40 days'))",
        (bob_id, "很久以前的问题", "很久以前的回答"),
    )
r = client.post("/audit-logs/cleanup", headers=ha)
res = r.get_json()
check("按保留天数清理掉 1 条过期日志",
      r.status_code == 200 and res["deleted_by_age"] == 1 and res["deleted_by_count"] == 0, res)
check("清理后剩余 3 条（未误删新日志）",
      client.get("/audit-logs", headers=ha).get_json()["total"] == 3)

# 按条数上限清理：把上限设为 1，应只保留最新 1 条
r = client.put("/config", headers=ha, json={"audit_max_rows": 1})
check("修改 audit_max_rows=1 成功", r.status_code == 200, r.get_json())
r = client.post("/audit-logs/cleanup", headers=ha)
res = r.get_json()
check("按条数上限清理掉 2 条", r.status_code == 200 and res["deleted_by_count"] == 2, res)
check("按条数上限清理后只剩 1 条",
      client.get("/audit-logs", headers=ha).get_json()["total"] == 1)

# 0 = 关闭对应清理
client.put("/config", headers=ha, json={"audit_retention_days": 0, "audit_max_rows": 0})
with storage.db() as conn:
    conn.execute(
        "INSERT INTO audit_logs (user_id, session_id, user_input, final_output, tool_calls, latency_ms, status, created_at) "
        "VALUES (?, NULL, ?, ?, '[]', 10, 'success', datetime('now','localtime','-999 days'))",
        (bob_id, "更早的问题", "更早的回答"),
    )
r = client.post("/audit-logs/cleanup", headers=ha)
check("保留策略全为 0 时不删除任何记录", r.get_json()["total_deleted"] == 0, r.get_json())

from internal.schedule.audit_cleanup import AuditCleanupScheduler

scheduler = AuditCleanupScheduler(interval_seconds=3600, run_on_start=False)
deleted = scheduler.run_once()
check("后台清理器 run_once 可独立运行且返回二元组",
      isinstance(deleted, tuple) and len(deleted) == 2, deleted)

# ---------- 7. 审计过滤：只有用了工具（或请求失败）才记录 ----------
from types import SimpleNamespace  # noqa: E402

from internal.service.chat_service import ChatService  # noqa: E402

svc = ChatService.__new__(ChatService)

with storage.db() as conn:
    before = conn.execute("SELECT COUNT(*) AS n FROM audit_logs").fetchone()["n"]
svc._record_audit({
    "user_id": bob_id, "session_id": None, "user_message": "纯聊天",
    "started_at": time.time(),
    "messages": [SimpleNamespace(content="纯聊天回答", tool_calls=[])],
})
with storage.db() as conn:
    after = conn.execute("SELECT COUNT(*) AS n FROM audit_logs").fetchone()["n"]
check("纯对话（未调用工具）不生成审计记录", after == before, (before, after))

svc._record_audit({
    "user_id": bob_id, "session_id": None, "user_message": "算一下 1+1",
    "started_at": time.time(),
    "messages": [
        SimpleNamespace(content="", tool_calls=[{"name": "calculator", "args": {}, "id": "t1"}]),
        SimpleNamespace(content="等于 2", tool_calls=[]),
    ],
})
with storage.db() as conn:
    row = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
check("调用工具的对话会记录且 tool_calls 有内容",
      row is not None and "calculator" in row["tool_calls"] and row["status"] == "success",
      dict(row) if row else None)

svc._record_failed_audit(bob_id, None, "触发失败的提问", [], time.time(), "boom")
with storage.db() as conn:
    row = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
check("失败请求即使没调用工具也记录（status=error）",
      row is not None and row["status"] == "error" and "boom" in row["final_output"],
      dict(row) if row else None)


class _BoomGraph:
    def invoke(self, _state):
        raise RuntimeError("模型炸了")


svc2 = ChatService.__new__(ChatService)
svc2.settings = SimpleNamespace(deepseek_api_key="test-key", deepseek_model="test-model")
svc2._build_graph = lambda *a, **k: _BoomGraph()
svc2.llm_factory = SimpleNamespace(for_user=lambda user_id: None)
before_fail = client.get("/audit-logs/me?limit=1", headers=hb).get_json()["total"]
try:
    svc2.chat(bob_id, "会失败的提问")
except RuntimeError:
    pass
latest_me = client.get("/audit-logs/me?limit=1", headers=hb).get_json()
check("chat() 抛异常时会自动补记一条失败审计",
      latest_me["total"] == before_fail + 1 and latest_me["items"][0]["status"] == "error",
      latest_me)

# ---------- 8. 删除审计记录：用户软删自己的，管理员硬删 ----------
storage.add_audit_log(alice_id, None, "alice 的工具记录", "ok", ["web_search"], 10, "success")
storage.add_audit_log(bob_id, None, "bob 要删除的记录", "ok", ["calculator"], 10, "success")
with storage.db() as conn:
    bob_log_id = conn.execute(
        "SELECT id FROM audit_logs WHERE user_input = 'bob 要删除的记录' ORDER BY id DESC LIMIT 1"
    ).fetchone()["id"]
    alice_log_id = conn.execute(
        "SELECT id FROM audit_logs WHERE user_input = 'alice 的工具记录' ORDER BY id DESC LIMIT 1"
    ).fetchone()["id"]

bob_total_before = client.get("/audit-logs/me", headers=hb).get_json()["total"]
check("普通用户不能删除别人的审计记录（404）",
      client.delete(f"/audit-logs/{alice_log_id}", headers=hb).status_code == 404)
check("越权删除失败后 alice 记录仍在",
      any(x["id"] == alice_log_id
          for x in client.get(f"/audit-logs?user_id={alice_id}", headers=ha).get_json()["items"]))

r = client.delete(f"/audit-logs/{bob_log_id}", headers=hb)
check("普通用户删除自己的记录返回软删",
      r.status_code == 200 and r.get_json().get("deleted") == "soft", r.get_json())
me = client.get("/audit-logs/me", headers=hb).get_json()
check("软删后自己的列表不再显示且 total 减 1",
      me["total"] == bob_total_before - 1 and all(x["id"] != bob_log_id for x in me["items"]), me)
admin_view = client.get(f"/audit-logs?user_id={bob_id}&limit=200", headers=ha).get_json()
target = next((x for x in admin_view["items"] if x["id"] == bob_log_id), None)
check("管理员仍能看到用户已删除的记录并带 deleted_by_user 标记",
      target is not None and int(target["deleted_by_user"]) == 1, target)

r = client.delete(f"/audit-logs/{bob_log_id}", headers=ha)
check("管理员删除后物理消失（硬删）",
      r.status_code == 200 and r.get_json().get("deleted") == "hard", r.get_json())
admin_after = client.get(f"/audit-logs?user_id={bob_id}&limit=200", headers=ha).get_json()
check("硬删后管理员也看不到", all(x["id"] != bob_log_id for x in admin_after["items"]))
check("删除不存在的记录返回 404",
      client.delete("/audit-logs/999999", headers=ha).status_code == 404)

r = client.delete(f"/audit-logs/{alice_log_id}", headers=ha)
check("管理员可以删除任意记录",
      r.status_code == 200 and r.get_json().get("deleted") == "hard", r.get_json())

# ---------- 9. 请求参数校验 ----------
bad_cases = [
    ("message 为 null", {"message": None}),
    ("message 为数字", {"message": 123}),
    ("message 为空", {"message": "   "}),
    ("缺少 message", {}),
    ("message 超过 8000 字符", {"message": "a" * 8001}),
    ("session_id 为字符串", {"message": "hi", "session_id": "abc"}),
    ("session_id 为布尔值", {"message": "hi", "session_id": True}),
    ("system 为数字", {"message": "hi", "system": 123}),
]
for label, payload in bad_cases:
    r = client.post("/chat", headers=hb, json=payload)
    check(f"/chat 参数非法（{label}）返回 400",
          r.status_code == 400 and r.is_json and "error" in r.get_json(),
          (r.status_code, r.data[:120]))
r = client.post("/chat", headers=hb, json=[1, 2])
check("/chat 请求体为数组返回 400", r.status_code == 400, r.status_code)
r = client.post("/chat/stream", headers=hb, json={"message": None})
check("/chat/stream 参数非法同样返回 400", r.status_code == 400, r.status_code)


# ---------- 10. max_tokens 生效 + 上下文裁剪 + Agent 工具隔离 ----------
from langchain_core.messages import AIMessage, ToolMessage  # noqa: E402
import internal.service.chat_service as cs_mod  # noqa: E402


class FakeBoundLLM:
    def __init__(self, parent, tools_enabled=False):
        self.parent = parent
        self.tools_enabled = tools_enabled

    def bind_tools(self, tools):
        self.parent.bound_tools = tools
        return FakeBoundLLM(self.parent, True)

    def bind_tools(self, tools):
        self.parent.bound_tools = tools
        return FakeBoundLLM(self.parent, True)

    def bind(self, **kwargs):
        self.parent.bind_kwargs.update(kwargs)
        return self

    def invoke(self, messages):
        parent = self.parent
        parent.invoke_log.append((self.tools_enabled, messages))
        if self.tools_enabled:
            if parent.always_tool:
                parent.rounds += 1
                return AIMessage(content="", tool_calls=[
                    {"name": parent.tool_name, "args": {}, "id": f"call_{parent.rounds}"}
                ])
            if not any(isinstance(m, ToolMessage) for m in messages):
                parent.rounds += 1
                return AIMessage(content="", tool_calls=[
                    {"name": parent.tool_name, "args": {}, "id": "call_1"}
                ])
            return AIMessage(content=parent.final_text)
        return AIMessage(content=parent.final_text)


class FakeGraphLLM:
    def __init__(self, tool_name="echo", final_text="最终回答", always_tool=False):
        self.tool_name = tool_name
        self.final_text = final_text
        self.always_tool = always_tool
        self.rounds = 0
        self.invoke_log = []
        self.bound_tools = None
        self.bind_kwargs = {}

    def bind(self, **kwargs):
        self.bind_kwargs = kwargs
        return FakeBoundLLM(self, False)

    def bind_tools(self, tools):
        self.bind_kwargs = {}
        self.bound_tools = tools
        return FakeBoundLLM(self, True)


class CountingTool:
    def __init__(self, name="echo", error=None):
        self.name = name
        self.error = error
        self.calls = 0

    def invoke(self, args):
        self.calls += 1
        if self.error:
            raise ValueError(self.error)
        return "ok"


class StubLLMFactory:
    def __init__(self, llm):
        self.llm = llm

    def for_user(self, user_id):
        return self.llm


def make_chat_service(llm, tools):
    svc = ChatService(
        llm_factory=StubLLMFactory(llm),
        settings=SimpleNamespace(deepseek_max_tokens=2048),
        rag_service=SimpleNamespace(
            retrieve_memories=lambda *a, **k: [],
            retrieve_hybrid=lambda *a, **k: [],
        ),
        mcp_tools=SimpleNamespace(get_tools=lambda: []),
    )
    svc._enabled_tools = lambda: tools
    return svc


llm = FakeGraphLLM()
svc_cfg = make_chat_service(llm, [])
old_temp = storage.get_setting("temperature", "0.7")
old_max = storage.get_setting("max_tokens", "4096")
storage.set_setting("temperature", "0.3")
storage.set_setting("max_tokens", "321")
try:
    svc_cfg._build_graph(llm)
finally:
    storage.set_setting("temperature", old_temp)
    storage.set_setting("max_tokens", old_max)
check("模型调用同时绑定了配置的 temperature 与 max_tokens",
      llm.bind_kwargs.get("temperature") == 0.3 and llm.bind_kwargs.get("max_tokens") == 321,
      llm.bind_kwargs)

# 回归：用真实 ChatDeepSeek 走到「构造请求参数」这一步（不发网络请求），
# 确认 max_tokens/temperature 真的进入 payload。
# 之前 bind(...).bind_tools(...) 会让 bind_tools 生成的新绑定丢掉已 bind 的参数，回复不受长度限制。
from langchain_deepseek import ChatDeepSeek  # noqa: E402

captured = {}


class _StopBeforeRequest(Exception):
    pass


_orig_payload = ChatDeepSeek._get_request_payload


def _spy_payload(self, input_, *, stop=None, **kwargs):
    payload = _orig_payload(self, input_, stop=stop, **kwargs)
    captured.update(
        max_tokens=payload.get("max_tokens"),
        temperature=payload.get("temperature"),
        tools=len(payload.get("tools") or []),
    )
    raise _StopBeforeRequest()


ChatDeepSeek._get_request_payload = _spy_payload
old_temp2 = storage.get_setting("temperature", "0.7")
old_max2 = storage.get_setting("max_tokens", "4096")
storage.set_setting("temperature", "0.3")
storage.set_setting("max_tokens", "60")
try:
    real_llm = ChatDeepSeek(model="deepseek-chat", api_key="test-key", base_url="http://127.0.0.1:9")
    svc_real = ChatService(
        llm_factory=StubLLMFactory(real_llm),
        settings=SimpleNamespace(deepseek_api_key="test-key", deepseek_max_tokens=2048, deepseek_model="deepseek-chat"),
        rag_service=SimpleNamespace(
            retrieve_memories=lambda *a, **k: [],
            retrieve_hybrid=lambda *a, **k: [],
        ),
        mcp_tools=SimpleNamespace(get_tools=lambda: []),
    )
    try:
        svc_real.chat(1, "hi")
    except Exception:
        pass
finally:
    ChatDeepSeek._get_request_payload = _orig_payload
    storage.set_setting("temperature", old_temp2)
    storage.set_setting("max_tokens", old_max2)

check("真实请求 payload 带上了 max_tokens=60 与 temperature=0.3",
      captured.get("max_tokens") == 60 and captured.get("temperature") == 0.3, captured)
check("真实请求仍正常携带绑定后的工具列表", (captured.get("tools") or 0) > 0, captured)

# 上下文裁剪：条数上限 + 字符预算 + 开头不留孤立助手消息
hist = []
for i in range(20):
    hist.append({"role": "user", "content": f"问{i}"})
    hist.append({"role": "assistant", "content": f"答{i}"})
old_m, old_c = cs_mod.MAX_HISTORY_MESSAGES, cs_mod.MAX_HISTORY_CHARS
cs_mod.MAX_HISTORY_MESSAGES, cs_mod.MAX_HISTORY_CHARS = 6, 100000
trimmed = cs_mod._trim_history(hist)
check("上下文按条数上限只保留最近 6 条且以用户消息开头",
      len(trimmed) == 6 and trimmed[0]["role"] == "user" and trimmed[-1]["content"] == "答19",
      trimmed)

cs_mod.MAX_HISTORY_MESSAGES, cs_mod.MAX_HISTORY_CHARS = 10, 40
trimmed = cs_mod._trim_history([
    {"role": "user", "content": "old" * 10},
    {"role": "user", "content": "u" * 20},
    {"role": "assistant", "content": "a" * 20},
])
check("上下文按字符预算裁剪（保留最近且不超预算）",
      [m["content"] for m in trimmed] == ["u" * 20, "a" * 20], trimmed)

# _build_messages 端到端：给会话塞 12 条历史，期望只带最近 4 条
conv_id = storage.create_conversation(bob_id)
for i in range(6):
    storage.add_message(conv_id, "user", f"历史问题{i}")
    storage.add_message(conv_id, "assistant", f"历史回答{i}")
cs_mod.MAX_HISTORY_MESSAGES, cs_mod.MAX_HISTORY_CHARS = 4, 100000
try:
    msgs = svc_cfg._build_messages(bob_id, "新的问题", conv_id, None)
finally:
    cs_mod.MAX_HISTORY_MESSAGES, cs_mod.MAX_HISTORY_CHARS = old_m, old_c
non_system = [m for m in msgs if m.type != "system"]
check("_build_messages 只带裁剪后的历史 + 当前问题",
      len(non_system) == 5 and non_system[-1].content == "新的问题"
      and non_system[0].type == "human" and non_system[0].content == "历史问题4",
      [m.content for m in non_system])

state_base = {
    "user_id": bob_id, "session_id": None, "user_message": "测试工具",
    "system": None, "started_at": time.time(), "messages": [],
}

# 未知工具：不崩溃，生成错误 ToolMessage 让模型继续答
llm_unknown = FakeGraphLLM(tool_name="no_such_tool", final_text="降级回答")
svc_unknown = make_chat_service(llm_unknown, [CountingTool("echo")])
result = svc_unknown._build_graph(llm_unknown).invoke(dict(state_base))
tool_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage)]
check("调用不存在的工具不会崩溃且返回错误 ToolMessage",
      result["messages"][-1].content == "降级回答"
      and len(tool_msgs) == 1 and "不存在" in tool_msgs[0].content,
      [getattr(m, "content", "") for m in result["messages"]])

# 工具抛异常：隔离成错误文本，请求不中断
llm_boom = FakeGraphLLM(tool_name="boom", final_text="工具失败也能答")
svc_boom = make_chat_service(llm_boom, [CountingTool("boom", error="工具炸了")])
result = svc_boom._build_graph(llm_boom).invoke(dict(state_base))
tool_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage)]
check("工具抛异常被隔离成 ToolMessage 错误文本，模型仍能作答",
      result["messages"][-1].content == "工具失败也能答"
      and len(tool_msgs) == 1 and "执行失败" in tool_msgs[0].content and "工具炸了" in tool_msgs[0].content,
      [getattr(m, "content", "") for m in result["messages"]])

# 工具轮数上限：模型每次都要求调工具，达到 MAX_TOOL_ROUNDS 后强制直接作答
echo = CountingTool("echo")
llm_loop = FakeGraphLLM(tool_name="echo", final_text="已达上限，直接回答", always_tool=True)
svc_loop = make_chat_service(llm_loop, [echo])
trace = []
result = svc_loop._build_graph(llm_loop, trace).invoke(dict(state_base))
check(f"工具最多执行 {cs_mod.MAX_TOOL_ROUNDS} 轮后强制模型直接作答",
      echo.calls == cs_mod.MAX_TOOL_ROUNDS
      and result["messages"][-1].content == "已达上限，直接回答"
      and any(tools_enabled is False for tools_enabled, _ in llm_loop.invoke_log)
      and len(trace) == cs_mod.MAX_TOOL_ROUNDS,
      (echo.calls, trace, [getattr(m, "content", "") for m in result["messages"]][-2:]))

print(f"\n全部 {passed} 项冒烟用例通过")
