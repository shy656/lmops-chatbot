# 聊天机器人 API 实现说明（学习笔记）

> 本文档记录本次在 `llmops` 项目中新增/修改的代码，配合源码一起学习。
> 后端用的是 **DeepSeek API**（OpenAI 兼容格式）。

---

## 一、这次做了什么

在现有的分层 Flask 项目里，实现了一个基于 **DeepSeek API** 的聊天机器人，并配了一个**网页聊天界面**：

| 接口 | 方法 | 说明 |
|---|---|---|
| `/` | GET | 网页聊天界面（前端） |
| `/ping` | GET | 健康检查（原有） |
| `/chat` | POST | 非流式对话，一次返回完整 JSON |
| `/chat/stream` | POST | SSE 流式对话，逐段返回文本增量 |

模型默认 `deepseek-chat`（DeepSeek-V3），支持多轮对话（客户端带 `history`）、自定义系统提示词（`system`）。

---

## 二、新增 vs 修改

### 新增文件

| 文件 | 作用 |
|---|---|
| `config/settings.py` | 从 `.env` 读配置（API Key、模型、max_tokens） |
| `internal/extension/app_module.py` | 依赖注入模块，注册 `Settings` 和 DeepSeek 客户端 |
| `internal/service/chat_service.py` | 业务逻辑层：调用 DeepSeek API（非流式 + 流式） |
| `internal/handler/chat_handler.py` | 控制器层：解析请求、错误处理、SSE 输出 |
| `internal/schema/chat_schema.py` | 请求/响应的数据结构（DTO） |
| `.env.example` | 配置模板（复制成 `.env` 后填真实值） |
| `.gitignore` | 忽略 `.env`、`env/` 等，保护密钥 |
| `templates/index.html` | 网页聊天界面结构 |
| `static/style.css` | 网页样式 |
| `static/app.js` | 前端逻辑：调 `/chat/stream`、解析 SSE 流 |

### 修改文件

| 文件 | 改动 |
|---|---|
| `internal/router/router.py` | 注册 `/`、`/chat`、`/chat/stream` 路由，注入 `ChatHandler` |
| `internal/handler/app_handler.py` | 新增 `index()` 返回聊天首页 |
| `internal/handler/__init__.py` | 导出 `ChatHandler` |
| `internal/schema/__init__.py` | 导出 `ChatMessage` / `ChatRequest` / `ChatResponse` |
| `internal/service/__init__.py` | 导出 `ChatService` |
| `internal/extension/__init__.py` | 导出 `AppModule` |
| `app/http/app.py` | `Injector([AppModule()])` 装配依赖 + 配置 `template_folder`/`static_folder` |
| `app.py` | 原来是个会报错的 `Flask()` 空壳，改成复用真实入口 |
| `requirements.txt` | 新增 `openai`、`python-dotenv` 依赖 |

---

## 三、整体架构与请求流程

```
HTTP 请求
   │
   ▼
┌─────────────────────────────────────────────┐
│  internal/router/router.py  路由层          │   URL → 控制器方法
│    /chat        -> ChatHandler.chat()       │
│    /chat/stream -> ChatHandler.chat_stream()│
└─────────────────────────────────────────────┘
   │
   ▼
┌─────────────────────────────────────────────┐
│  internal/handler/chat_handler.py  控制器层 │   解析请求、参数校验、
│                                            │   调服务、组装响应
└─────────────────────────────────────────────┘
   │
   ▼
┌─────────────────────────────────────────────┐
│  internal/service/chat_service.py  业务层   │   真正调用 DeepSeek API
│    chat()  /  chat_stream()                 │   （纯逻辑，不碰 HTTP）
└─────────────────────────────────────────────┘
   │
   ▼
┌─────────────────────────────────────────────┐
│  internal/schema/chat_schema.py  数据结构   │   ChatRequest / ChatResponse
└─────────────────────────────────────────────┘

依赖注入（injector）负责把 ChatHandler -> ChatService -> DeepSeek 客户端 串起来
```

**为什么要分层？**
- 控制器（handler）只管 HTTP 的进出：收 JSON、回 JSON。
- 业务逻辑（service）不管 HTTP，只调 DeepSeek。以后换框架（比如换 FastAPI），service 层不用动。

---

## 四、逐文件详解

### 1. `config/settings.py` —— 配置

```python
from dotenv import load_dotenv
load_dotenv()          # 把 .env 里的键值读到 os.environ（不覆盖已存在的变量）

@dataclass(frozen=True)
class Settings:
    deepseek_api_key: str | None = os.getenv("DEEPSEEK_API_KEY")          # 读密钥
    deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")    # 带默认值
    deepseek_max_tokens: int = int(os.getenv("DEEPSEEK_MAX_TOKENS", "4096"))
```

**要点**：
- `load_dotenv()` 在模块 import 时执行，之后 `os.getenv` 才能读到 `.env` 的值。
- `frozen=True`：配置对象创建后不可改，避免运行中被意外篡改。
- `os.getenv("KEY", 默认值)`：第二个参数是「读不到时」的兜底值。
- **密钥就在这个文件里被读取**，你只需改 `.env` 里的 `DEEPSEEK_API_KEY`。

### 2. `internal/extension/app_module.py` —— 依赖注入

```python
from injector import Module, provider, singleton
from openai import OpenAI

class AppModule(Module):
    @singleton
    @provider
    def provide_settings(self) -> Settings:
        return Settings()

    @singleton
    @provider
    def provide_deepseek(self, settings: Settings) -> OpenAI:
        # DeepSeek 的 API 是 OpenAI 兼容格式，用 openai SDK + 自定义 base_url
        return OpenAI(
            api_key=settings.deepseek_api_key or "MISSING_API_KEY",  # 占位，未配置时由 service 拦截
            base_url=settings.deepseek_base_url,
        )
```

**要点**：
- DeepSeek 官方推荐直接用 `openai` SDK，把 `base_url` 指向 `https://api.deepseek.com`。
- `@provider`：告诉 injector「这个对象怎么创建」；`@singleton`：整个应用只创建一个客户端实例复用。
- `provide_deepseek` 的参数 `settings: Settings` 是依赖——injector 会自动先调 `provide_settings` 拿到 `Settings` 再传进来。
- **为什么用占位 key**：新版 `openai` SDK 在构造客户端时就会强制校验 key（没 key 直接抛错）。用占位 key 让服务没配 key 时也能启动，真正调用前由 service 层检查并给出清晰提示。

### 3. `internal/schema/chat_schema.py` —— 数据结构

```python
@dataclass
class ChatRequest:
    message: str                       # 用户本次输入（必填）
    history: list[ChatMessage] = field(default_factory=list)  # 历史（可选）
    system: str | None = None          # 系统提示词（可选）

    @classmethod
    def from_dict(cls, data: dict) -> "ChatRequest":
        """把 JSON dict 转成对象；字段缺失/类型错误会抛 KeyError/TypeError"""
        history = [ChatMessage(role=i["role"], content=i["content"])
                   for i in data.get("history", [])]
        return cls(message=data["message"], history=history, system=data.get("system"))

    def to_messages(self) -> list[dict]:
        """组装消息列表 = 历史 + 当前消息（system 由 service 层另外处理）"""
        messages = [{"role": m.role, "content": m.content} for m in self.history]
        messages.append({"role": "user", "content": self.message})
        return messages
```

**要点**：
- `@classmethod from_dict`：把「外部输入（dict）」和「内部对象（dataclass）」解耦。
- `field(default_factory=list)`：**必须用 factory**，不能用 `=[]`，否则多个实例共享同一个 list（Python 经典坑）。
- DeepSeek 是无状态的，多轮对话要客户端把历史全传回来。

### 4. `internal/service/chat_service.py` —— 业务逻辑（核心）

```python
@inject
@dataclass
class ChatService:
    client: OpenAI      # 由 AppModule 注入
    settings: Settings  # 由 AppModule 注入

    def chat(self, messages, system=None) -> ChatResponse:
        self._ensure_key()          # 未配 key 先拦截
        response = self.client.chat.completions.create(
            model=self.settings.deepseek_model,
            max_tokens=self.settings.deepseek_max_tokens,
            messages=self._build_messages(messages, system),
        )
        choice = response.choices[0]
        return ChatResponse(
            reply=choice.message.content or "",
            model=response.model,
            finish_reason=choice.finish_reason,   # OpenAI 叫 finish_reason
            usage=self._extract_usage(response.usage),
        )

    def chat_stream(self, messages, system=None):
        self._ensure_key()
        stream = self.client.chat.completions.create(
            model=self.settings.deepseek_model,
            max_tokens=self.settings.deepseek_max_tokens,
            messages=self._build_messages(messages, system),
            stream=True,
        )
        for chunk in stream:
            delta = chunk.choices[0].delta.content
            if delta:               # 首尾块 content 可能是 None
                yield delta

    @staticmethod
    def _build_messages(messages, system):
        """OpenAI 格式没有顶层 system 参数，system 提示词作为第一条消息传入"""
        if system:
            return [{"role": "system", "content": system}] + messages
        return messages
```

**要点**：
- **OpenAI 兼容格式的关键差异**：`chat.completions.create` 没有顶层 `system` 参数，system 提示词要作为 `{"role": "system", ...}` 消息放在 `messages` 列表最前面。
- `messages.create` 返回 `response.choices[0].message.content`；`stream=True` 时逐块取 `chunk.choices[0].delta.content`。
- 流式里 `delta.content` 在某些块是 `None`（比如首尾块），要 `if delta` 过滤。
- OpenAI 的结束标记是 `finish_reason`（如 `"stop"`、`"length"`），对应 Claude 里的 `stop_reason`。
- 服务层**不 import flask**——保持纯逻辑，方便测试和复用。

### 5. `internal/handler/chat_handler.py` —— 控制器

```python
@inject
@dataclass
class ChatHandler:
    chat_service: ChatService

    def chat(self):
        req = self._parse_request()          # 解析 + 校验
        if isinstance(req, tuple):           # 校验失败 -> (error_response, status)
            return req
        try:
            resp = self.chat_service.chat(req.to_messages(), system=req.system)
        except RuntimeError as e:                 # 未配密钥等本地错误 -> 500
            return jsonify({"error": str(e)}), 500
        except openai.APIStatusError as e:        # 4xx/5xx -> 对应状态码
            return jsonify({"error": e.message}), e.status_code
        except openai.APIConnectionError as e:    # 网络错误 -> 502
            return jsonify({"error": str(e)}), 502
        return jsonify(resp.to_dict())

    def chat_stream(self):
        req = self._parse_request()
        if isinstance(req, tuple):
            return req
        def generate():
            try:
                for delta in self.chat_service.chat_stream(...):
                    yield f"data: {json.dumps({'delta': delta}, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            except RuntimeError as e:
                yield f"data: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"
            except openai.APIStatusError as e:
                yield f"data: {json.dumps({'error': e.message}, ensure_ascii=False)}\n\n"
            ...
        return Response(generate(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", ...})
```

**要点**：
- 控制器职责：**进**（解析 JSON）→ **调服务** → **出**（组装响应 / 状态码）。
- 错误处理分三类：本地配置错误（`RuntimeError`，500）、API 错误（`APIStatusError`，映射状态码）、网络错误（`APIConnectionError`，502）。
- 流式（SSE）：响应头已发出，无法再改状态码，错误只能通过 `data: {"error": ...}` 事件传给客户端。
- SSE 格式：每个事件 = `data: 内容\n\n`（空行分隔），`[DONE]` 表示结束。
- `ensure_ascii=False`：让中文以 UTF-8 原样输出，而不是 `\uXXXX`。
- **不要**加 `direct_passthrough=True`：它会让 Flask 跳过 str→bytes 编码，把字符串直接交给 WSGI 服务器导致连接中断（详见第八节「常见坑」）。

### 6. `internal/router/router.py` —— 路由（修改）

```python
@inject
@dataclass
class Router:
    app_handler: AppHandler
    chat_handler: ChatHandler          # 新增依赖

    def register_router(self, app):
        bp = Blueprint("llmops", __name__, url_prefix="")
        bp.add_url_rule("/", view_func=self.app_handler.index)
        bp.add_url_rule("/ping", view_func=self.app_handler.ping)
        bp.add_url_rule("/chat", view_func=self.chat_handler.chat, methods=["POST"])
        bp.add_url_rule("/chat/stream", view_func=self.chat_handler.chat_stream, methods=["POST"])
        app.register_blueprint(bp)
```

**要点**：`@inject` 会自动把 `ChatHandler`（及其依赖链）注入进 `Router`，无需手动 new。

### 7. `app/http/app.py` —— 装配入口（修改）

```python
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parents[2]   # 项目根目录

injector = Injector([AppModule()])
app = Http(__name__, router=injector.get(Router),
           template_folder=str(BASE_DIR / "templates"),
           static_folder=str(BASE_DIR / "static"))
```

**要点**：
- `injector.get(Router)` 会沿着依赖图**自动递归创建** Router → ChatHandler → ChatService → 客户端 + Settings。
- `__name__` 是 `app.http.app`，Flask 默认会去 `app/http/` 下找模板；用 `template_folder`/`static_folder` 显式指到项目根目录的 `templates/` 和 `static/`。

---

## 五、学习要点总结

1. **分层架构**：router（路由）→ handler（控制器）→ service（业务）→ schema（数据结构），每层职责单一，service 层不依赖 HTTP。
2. **依赖注入（injector）**：`@inject` 声明需求、`@provider` 声明如何创建、`@singleton` 复用实例；入口用 `injector.get()` 触发递归装配。
3. **OpenAI 兼容格式**：DeepSeek 用 `openai` SDK + `base_url`；`system` 提示词作为消息列表第一条，不是顶层参数。
4. **流式输出（SSE）**：用生成器 `yield` + `text/event-stream` + `data: ...\n\n` 格式，让前端边生成边显示。
5. **错误处理分层**：本地配置错误 → 500；API 错误（`APIStatusError`）→ 对应状态码；网络错误（`APIConnectionError`）→ 502；流式里错误走 SSE error 事件。
6. **配置管理**：敏感信息（API Key）放 `.env`，用 `python-dotenv` 加载，`.gitignore` 保护不泄露。
7. **无状态多轮对话**：DeepSeek 不记忆，客户端每次把 `history` 传回来；服务端只转发。

---

## 六、怎么跑起来

```bash
# 1. 配置密钥（首次，只需这一步你自己填 key）
cp .env.example .env        # 然后编辑 .env，填 DEEPSEEK_API_KEY=sk-...

# 2. 启动
python app.py

# 3. 测试
curl -X POST http://127.0.0.1:5000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "用一句话解释什么是依赖注入"}'
```

---

## 七、建议的练习

学完这套代码后，可以试着：

1. 给 `/chat` 加一个 `temperature` 之类的参数，透传到 service。
2. 把 `history` 存到服务端（内存 dict / 数据库），实现「带会话 id」的有状态对话。
3. 把 handler 层换成 FastAPI，观察 service 层「完全不用改」这件事。
4. 把 `deepseek-chat` 换成 `deepseek-reasoner`（推理模型），对比思考过程输出。

---

## 八、网页前端与常见坑

### 8.1 前端三件套（`templates/` + `static/`）

这是 Flask 的标准目录约定：

- `templates/index.html`：由 `render_template("index.html")` 渲染。
- `static/style.css`、`static/app.js`：由 `url_for('static', filename='app.js')` 引用。

页面里写 `{{ url_for('static', filename='app.js') }}`，Flask 会替换成 `/static/app.js` 的真实路径。

### 8.2 前端如何读流式（SSE）

浏览器用 `fetch` 拿到流，`resp.body.getReader()` 逐块读，按 `\n\n` 分割事件、解析 `data: {...}`：

```js
const resp = await fetch('/chat/stream', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ message, history }),
});
const reader = resp.body.getReader();          // 拿到可读流
const decoder = new TextDecoder('utf-8');
let buffer = '';
while (true) {
  const { done, value } = await reader.read();
  if (done) break;
  buffer += decoder.decode(value, { stream: true });
  // 按 "\n\n" 切分事件，逐个解析 "data: {...}" 行，把 delta 追加到气泡
}
```

多轮对话：前端用一个 `history` 数组记录已完成的消息，每次请求把它一并传回后端。

### 8.3 常见坑：流式响应必须写 bytes（`direct_passthrough`）

**现象**：非流式 `/chat` 正常，流式 `/chat/stream` 却在浏览器里报 `network error`（curl 显示「部分传输 / 连接中断」），服务端日志出现：

```
AssertionError: applications must write bytes
```

**原因**：一开始在流式接口里写了 `Response(generate(), direct_passthrough=True)`。`direct_passthrough=True` 会让 Flask **跳过「字符串 → bytes」的编码**，把 `generate()` 里 `yield` 出来的字符串（`"data: ..."`）直接交给 WSGI 服务器；而 WSGI 服务器（Werkzeug）只接受 **bytes**，收到 str 就抛错并中断连接。

**修复**：去掉 `direct_passthrough=True`，让 Flask 正常把 str 编码成 bytes：

```python
return Response(generate(), mimetype="text/event-stream",
                headers={"Cache-Control": "no-cache", ...})   # 不写 direct_passthrough
```

**记住**：
- Flask 的 `Response` 接受生成器时，本身就是**边生成边发送**的（惰性迭代），不需要 `direct_passthrough`。
- 流式生成器里 `yield` 字符串即可，Flask 会自动编码成 bytes。
- 排查「非流式正常、流式报 network error」时，优先看服务端日志有没有 `applications must write bytes`。
