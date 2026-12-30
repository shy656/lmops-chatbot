# llmops

基于 DeepSeek API 的聊天机器人服务，采用分层架构（handler → service）+ `injector` 依赖注入。

主要能力：多轮流式对话、长期记忆、知识库 RAG（向量 + 关键词混合检索，可自动降级）、插件 / MCP 工具调用（ReAct）、内容审核、多用户鉴权与数据隔离、工具调用审计、审计日志保留策略。

## 目录结构

```
llmops/
├── app.py                          # 项目入口
├── app/http/app.py                 # 构建 Flask 应用（injector 装配、日志、定时清理）
├── config/settings.py              # 环境变量配置（读取 .env）
├── internal/
│   ├── extension/app_module.py     # 依赖注入模块（DeepSeek / RagService / MCP）
│   ├── handler/                    # 控制器：解析请求、返回响应
│   ├── router/router.py            # 路由注册
│   ├── schema/chat_schema.py       # 聊天请求/响应校验
│   ├── middleware/auth.py          # 全局 JWT 校验 + 角色权限
│   ├── schedule/audit_cleanup.py   # 审计日志后台定期清理
│   └── service/                    # 业务逻辑层
│       ├── chat_service.py         # LangGraph：prepare → model ⇄ tools → save
│       ├── rag_service.py          # Chroma 向量库 + 混合检索
│       ├── knowledge.py            # 关键词检索（RAG 降级用）
│       ├── storage.py              # SQLite 持久化（WAL + 索引）
│       ├── auth_service.py         # 密码哈希 + JWT 签发/验证
│       ├── moderation_service.py   # 内容审核
│       ├── loaders.py              # 上传文件解析
│       ├── mcp_tools.py            # MCP 工具加载
│       ├── plugins.py / plugin_catalog.py  # 内置插件工具
│       ├── usage.py                # token 用量提取、成本估算与写入
│       └── config_service.py       # 设置项读写与校验
├── templates/ static/              # Flask 自带页面（登录 + 会话 + 流式对话）
├── storage/                        # 运行时数据（已 gitignore）：SQLite、上传文件、向量库
├── tests/                          # pytest 测试（临时数据库，不联网；含 test_usage.py）
├── docs/eval-report.md             # RAG 评测报告（指标与分析）
├── eval_data.py                    # RAG 评测数据集（10 篇文档 / 15 个问题）
├── test_smoke.py                   # 手动/CI 冒烟脚本（82 项）
├── verify_manual.py                # 对着运行中的服务做参数校验验证
├── test_recall.py                  # 检索评测：关键词 / 向量 / 混合 Recall@3、MRR
├── test_eval.py                    # 端到端评测：生成 + LLM-as-judge 打分
├── requirements.txt
└── requirements-dev.txt            # 开发依赖（pytest）
```

## 快速开始

```bash
# 1. 安装依赖（使用项目自带虚拟环境 env；没有的话自行 python -m venv env）
env\Scripts\python.exe -m pip install -r requirements.txt

# 2. 配置环境变量
copy .env.example .env
#    编辑 .env，至少填入 DEEPSEEK_API_KEY

# 3. 启动服务（默认 http://127.0.0.1:5000）
env\Scripts\python.exe app.py

# 4. 健康检查
curl http://127.0.0.1:5000/ping
```

仓库里另有独立的 React 前端（Vite，默认 `http://localhost:5173`），对接同一套后端接口。

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 空 | DeepSeek API Key（必需） |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | 接口地址 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 模型名（`deepseek-chat` / `deepseek-reasoner`） |
| `DEEPSEEK_MAX_TOKENS` | `4096` | 默认最大输出 token（设置里改 `max_tokens` 会覆盖） |
| `DEEPSEEK_PRICE_INPUT_PER_M` | `2.0` | 成本估算：输入（缓存未命中）价格，元 / 百万 token |
| `DEEPSEEK_PRICE_CACHE_INPUT_PER_M` | `0.5` | 成本估算：输入（缓存命中）价格，元 / 百万 token |
| `DEEPSEEK_PRICE_OUTPUT_PER_M` | `8.0` | 成本估算：输出价格，元 / 百万 token |
| `ZHIPU_API_KEY` | 空 | 智谱 embedding Key；不填时 RAG 自动降级为关键词检索 |
| `ZHIPU_BASE_URL` | `https://open.bigmodel.cn/api/paas/v4/` | 智谱接口地址 |
| `ZHIPU_EMBEDDING_MODEL` | `embedding-2` | embedding 模型 |
| `SECRET_KEY` | 开发默认值 | JWT 签名密钥，生产务必修改 |
| `TOKEN_EXPIRE_HOURS` | `24` | 登录 token 有效期（小时） |
| `HOST` / `PORT` | `127.0.0.1` / `5000` | 监听地址和端口 |
| `FLASK_DEBUG` | `0` | 设为 `1` 开启调试器，生产必须为 0 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `MAX_TOOL_ROUNDS` | `4` | 单次对话最多执行几轮工具调用 |
| `MAX_HISTORY_MESSAGES` | `40` | 带入上下文的历史消息条数上限 |
| `MAX_HISTORY_CHARS` | `12000` | 带入上下文的历史总字符预算 |
| `AUDIT_CLEANUP_INTERVAL_SECONDS` | `21600` | 审计清理任务运行间隔（秒，默认 6 小时） |

## 鉴权约定

- 除 `/`、`/ping`、`/static/*`、`/auth/register`、`/auth/login` 外，所有接口都需要请求头：
  `Authorization: Bearer <token>`。
- **第一个注册的用户自动成为管理员（admin）**，之后注册的都是普通用户（user）。
- 注册密码要求：≥ 10 位，且同时包含字母和数字。
- 管理员专属：`/config`、`/audit-logs`（全量/筛选/清理）、`/admin/users`。
- 数据按 `user_id` 隔离：会话、消息、记忆、文档、上传文件都只能访问自己的；访问他人资源返回 404。

## API

响应错误统一为 `{"error": "说明"}`，配合 4xx/5xx 状态码。

### 基础

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/` | 公开 | 内置聊天页面 |
| GET | `/ping` | 公开 | 健康检查，返回 `{"ping": "pong"}` |

### 鉴权

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/register` | `{"username","password"}` → 201 `{"id","username"}` |
| POST | `/auth/login` | `{"username","password"}` → `{"token","username","role"}` |
| GET | `/auth/me` | 当前登录用户 `{"id","username","role"}` |

### 聊天

**POST `/chat`**（非流式）与 **POST `/chat/stream`**（SSE 流式）请求体：

```json
{
  "message": "你好，介绍一下你自己",
  "session_id": 1,
  "system": "你是一个乐于助人的助手（可选）"
}
```

- `message`：必填，非空字符串，≤ 8000 字符
- `session_id`：可选，整数或 `null`；传入时服务端按会话加载历史（自动裁剪），必须属于当前用户，否则 404
- `system`：可选，字符串或 `null`，≤ 4000 字符
- 参数不合法返回 **400**

`/chat` 成功响应：`{"reply": "...", "model": "deepseek-chat"}`。

`/chat/stream` 返回 `text/event-stream`，逐段输出文本增量，以 `[DONE]` 结束：

```
data: {"delta": "依赖注入"}
data: {"delta": "是指……"}

data: [DONE]
```

出错时推送 `data: {"error": "..."}`。

### 会话

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/conversations` | 会话列表（含 `last_message`），按最新在前 |
| POST | `/conversations` | 新建会话 → `{"id","title"}` |
| GET | `/conversations/<id>` | 会话详情（含 `messages`） |
| DELETE | `/conversations/<id>` | 删除会话及其消息 |
| DELETE | `/conversations/<id>/messages/<message_id>` | 删除消息（连同其问答对） |

### 长期记忆

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/memories` | 记忆列表 |
| POST | `/memories` | `{"content": "..."}` 手动新增记忆 |
| DELETE | `/memories/<id>` | 删除记忆（同步删向量） |

开启 `auto_memory` 时，聊天结束会在后台从对话中提取长期记忆；向量检索不可用时聊天会降级用关键词匹配记忆。

### 知识库

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/documents` | 文档列表（含 `size` 字符数） |
| POST | `/documents` | `{"title","content"}` 纯文本新增 |
| POST | `/documents/upload` | 表单字段 `file`；仅支持 `.pdf .csv .txt .md`，最大 10MB（超限 413 JSON）；文件存到 `storage/uploads/<user_id>/<uuid>.<ext>` |
| GET | `/documents/<id>` | 文档详情（含正文） |
| PUT | `/documents/<id>` | `{"title","content"}` 更新并重建向量 |
| DELETE | `/documents/<id>` | 删除文档、向量和上传的物理文件 |

语义检索（Chroma）不可用时自动降级为关键词检索（`knowledge.py`）；文档向量按 `doc_id` 建索引，记忆向量按 `memory_id` 建索引，同名文档不会互相覆盖。

### 插件与工具

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/plugin-store` | 插件目录 + 安装/启用状态 + 配置 |
| POST | `/plugin-store/<plugin_id>/install` | 安装并启用 |
| POST | `/plugin-store/<plugin_id>/config` | `{"config": {...}}` 保存配置 |
| DELETE | `/plugin-store/<plugin_id>` | 停用插件 |

聊天时启用的插件 + MCP 工具会绑定给模型，走 LangGraph ReAct 循环（最多 `MAX_TOOL_ROUNDS` 轮；未知工具 / 工具异常会转成错误文本回传模型，不中断请求）。

### 配置（仅管理员）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/config` | 读取当前全部设置 |
| PUT | `/config` | 部分更新；先整体校验再一次性写入，任一项非法返回 400 且不写入 |

可配置项：

| 键 | 默认 | 说明 |
|---|---|---|
| `auto_memory` | `true` | 是否自动提取长期记忆 |
| `temperature` | `0.7` | 采样温度，0 ~ 2 |
| `max_tokens` | `4096` | 单次回复最大输出 token，1 ~ 8192（实际绑定到模型请求） |
| `system_prompt` | 空 | 全局系统提示词 |
| `moderation_llm` | `false` | 是否启用 LLM 细粒度内容审核 |
| `audit_retention_days` | `30` | 审计日志按天保留；`0` 关闭按天清理 |
| `audit_max_rows` | `5000` | 审计日志最多保留条数；`0` 不限制 |

### 审计日志

审计条件：**本次请求调用了工具**，或**请求失败（`status=error`）** 才会生成记录；普通纯对话不记录。

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/audit-logs` | 管理员 | 支持 `user_id`、`limit`、`offset`；返回全部记录（含软删除标记） |
| GET | `/audit-logs/me` | 登录用户 | 只看自己的记录（不含自己已软删的） |
| DELETE | `/audit-logs/<id>` | 登录用户 | 普通用户只能软删自己的记录（仅自己列表隐藏，管理员仍可见）；管理员物理删除任意记录 |
| POST | `/audit-logs/cleanup` | 管理员 | 立即按保留策略清理一次，返回 `{"deleted_by_age","deleted_by_count","total_deleted"}` |

后台 `AuditCleanupScheduler` 在启动时清理一次，之后每 `AUDIT_CLEANUP_INTERVAL_SECONDS` 秒清理一次。

记录字段：`id, user_id, session_id, user_input, final_output, tool_calls(JSON), latency_ms, status, deleted_by_user, created_at`。

### Token 用量与成本

每次模型调用（流式 / 非流式）从返回中提取 `usage` 并写入 `token_usage` 表；统计覆盖**对话、后台记忆提取（`kind=memory`）、LLM 内容审核（`kind=moderation`）**，不含 embedding 调用。按环境变量配置的价格估算成本（区分输入未命中 / 缓存命中 / 输出），用量写入失败只记日志、不影响对话。

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/usage/me` | 登录用户 | 只看自己的用量；`?days=` 默认 30，范围 1~365 |
| GET | `/usage` | 管理员 | 全站汇总；支持 `days`、`user_id` 筛选，并返回 `by_user` 每个用户的汇总 |

响应结构：

```json
{
  "days": 30,
  "summary": {"requests": 12, "prompt_tokens": 5300, "completion_tokens": 890,
              "cached_tokens": 384, "total_tokens": 6190, "cost": 0.01202},
  "by_day": [{"date": "2026-12-30", "requests": 12, "prompt_tokens": 5300,
              "completion_tokens": 890, "total_tokens": 6190, "cost": 0.01202}],
  "by_kind": [{"kind": "chat", "requests": 10, "total_tokens": 5600, "cost": 0.0112}],
  "pricing": {"currency": "CNY", "unit": "元 / 百万 token",
              "input_per_m": 2.0, "cache_input_per_m": 0.5, "output_per_m": 8.0}
}
```

管理员 `/usage` 额外带 `by_user: [{user_id, username, requests, prompt_tokens, completion_tokens, total_tokens, cost}]`。`days` 非法（非整数或超出 1~365）、`user_id` 非整数返回 400。

### 用户管理（仅管理员）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/admin/users` | 用户列表 `[{id, username, role, created_at}]` |
| DELETE | `/admin/users/<id>` | 删除用户（不能删除自己） |

## 分页约定

- `/audit-logs`、`/audit-logs/me` **始终**返回分页对象：
  `{"items": [...], "total": N, "limit": L, "offset": O}`
- `/conversations`、`/documents`、`/memories`：
  - 不带 `limit`/`offset` 时保持旧的**数组**返回（兼容现有前端）；
  - 带任一参数时返回分页对象 `{"items", "total", "limit", "offset"}`。
- 参数校验：`limit` 取 1 ~ 200（默认 20），`offset` ≥ 0（默认 0），非法返回 400。

## 数据与安全

- SQLite 位于 `storage/llmops.db`，开启 **WAL**、`busy_timeout=5000`，并为用户/会话/消息/记忆/文档/审计/token 用量查询建立索引。
- 数据库、上传文件、向量库都在 `storage/` 下，已被 `.gitignore` 忽略；`.env` 同样不入库。
- 上传限制：仅 `.pdf/.csv/.txt/.md`，最大 10MB，按用户子目录 + UUID 存储，删除文档时清理物理文件。
- `debug` 默认关闭，生产请保持 `FLASK_DEBUG=0` 并修改 `SECRET_KEY`。

## 评测结果

完整报告见 [`docs/eval-report.md`](docs/eval-report.md)。数据集为 `eval_data.py` 的 10 篇制度文档 / 15 个问题，脚本在临时库 + 临时向量库中运行，不影响真实数据。

**检索（top_k=3）**

| 检索方式 | Recall@3 | MRR@3 |
|---|---|---|
| 关键词检索 | 100.0% | 1.000 |
| 纯向量检索 | 60.0% | 0.489 |
| 混合检索（RRF） | 93.3% | 0.756 |

**端到端（混合检索 + `deepseek-chat` + LLM-as-judge）**：平均正确性 **4.73/5**，平均忠实度 **5.00/5**（14/15 题正确；唯一错题是混合检索漏掉了目标文档，模型如实回答"资料中没有"，未编造）。结论：生成侧稳定，瓶颈主要在检索召回。

```bash
# 复现评测（需要 .env 中的 API Key）
env\Scripts\python.exe test_recall.py
env\Scripts\python.exe test_eval.py

# pytest 套件（临时数据库，不连真实 LLM / embedding / MCP）
env\Scripts\python.exe -m pip install -r requirements-dev.txt
env\Scripts\python.exe -m pytest

# 完整冒烟脚本（82 项）
env\Scripts\python.exe test_smoke.py

# 对着已启动的 5000 服务验证参数校验 / 当前配置（会提示输入用户名密码）
env\Scripts\python.exe verify_manual.py
```
