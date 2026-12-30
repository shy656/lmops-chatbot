# llmops

基于 DeepSeek API 的聊天机器人服务，采用分层架构（handler → service）+ `injector` 依赖注入。

主要能力：多轮流式对话、长期记忆、知识库 RAG（向量 + 关键词混合检索，可自动降级）、插件 / MCP 工具调用（ReAct）、内容审核、多用户鉴权与数据隔离、工具调用审计、审计日志保留策略、BYOK（用户自带 DeepSeek Key，可选自带智谱 Key）、个人偏好设置、开放注册与限流、文档/上传配额、账号管理（创建 / 禁用 / 角色 / 重置密码 / 级联删除）、管理员数据备份与恢复。

生产环境默认以 **waitress** 多线程 WSGI 服务器运行（`python app.py`），改密 / 重置密码 / 禁用账号会使旧 token 立即失效（`token_version`）。

## 目录结构

```
llmops/
├── app.py                          # 项目入口（waitress 多线程 WSGI；FLASK_DEBUG=1 才走 Flask 调试服务器）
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
│       ├── rag_service.py          # Chroma 向量库 + 混合检索（按用户解析智谱 Key）
│       ├── knowledge.py            # 关键词检索（RAG 降级用）
│       ├── storage.py              # SQLite 持久化（WAL + 索引）
│       ├── auth_service.py         # 密码哈希 + JWT 签发/验证
│       ├── moderation_service.py   # 内容审核
│       ├── loaders.py              # 上传文件解析
│       ├── mcp_tools.py            # MCP 工具加载
│       ├── plugins.py / plugin_catalog.py  # 内置插件工具
│       ├── usage.py                # token 用量提取、成本估算与写入
│       ├── key_vault.py            # 用户 API Key 加密存储与脱敏
│       ├── llm_factory.py          # 按用户解析 Key 创建模型客户端
│       ├── rate_limit.py           # 进程内滑动窗口限流（注册/登录/对话）
│       ├── bootstrap.py            # 按环境变量预置管理员/演示账号
│       ├── backup_service.py       # 管理员数据备份导出与恢复（数据库快照 + 上传文件 + 向量库）
│       └── config_service.py       # 平台配置 + 个人偏好的读写与校验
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

# 3. 启动服务（默认 waitress 多线程，http://127.0.0.1:5000）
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
| `HOST` / `PORT` | `0.0.0.0` / `5000` | 监听地址和端口 |
| `WAITRESS_THREADS` | `8` | waitress 工作线程数（并发请求数上限） |
| `FLASK_DEBUG` | `0` | 设为 `1` 改用 Flask 开发服务器并开启调试器，生产必须为 0 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `MAX_TOOL_ROUNDS` | `4` | 单次对话最多执行几轮工具调用 |
| `MAX_HISTORY_MESSAGES` | `40` | 带入上下文的历史消息条数上限 |
| `MAX_HISTORY_CHARS` | `12000` | 带入上下文的历史总字符预算 |
| `AUDIT_CLEANUP_INTERVAL_SECONDS` | `21600` | 审计清理任务运行间隔（秒，默认 6 小时） |
| `API_KEY_ENCRYPTION_KEY` | 空 | 用户 API Key 加密主密钥；不填则用 `SECRET_KEY` 派生（上线后不要修改） |
| `REQUIRE_USER_API_KEY` | `1` | 普通用户是否必须自带 Key 才能对话（管理员始终可回退平台 Key） |
| `REQUIRE_USER_ZHIPU_KEY` | `1` | 普通用户是否必须自带智谱 Key 才能启用向量检索；`0` 时普通用户也可回退平台 `ZHIPU_API_KEY`（未填且不允许回退时自动降级关键词检索） |
| `MAX_DOCUMENTS_PER_USER` | `50` | 单用户文档数量上限初始值（0 不限制；管理员可热更新） |
| `MAX_UPLOAD_MB` | `10` | 单文件上传大小上限初始值（MB，1~100；管理员可热更新） |
| `MAX_DOCUMENT_CHARS` | `200000` | 单文档字符数上限初始值（0 不限制；管理员可热更新） |
| `ALLOW_REGISTER` | `1` | 开放注册的初始默认值；运行时以管理员配置 `allow_register` 为准 |
| `REGISTER_LIMIT_PER_HOUR` | `5` | 同一 IP 每小时最多注册次数（0 不限制） |
| `LOGIN_LIMIT_PER_15MIN` | `20` | 同一 IP + 用户名 15 分钟内最多登录尝试次数（0 不限制） |
| `CHAT_LIMIT_PER_MINUTE` | `30` | 每个用户每分钟最多对话次数（0 不限制） |
| `TRUST_PROXY` | `0` | 设为 `1` 时从 `X-Forwarded-For` 取客户端 IP（仅部署在可信网关后面时开启） |

## 鉴权约定

- 除 `/`、`/ping`、`/auth/config`、`/auth/register`、`/auth/login` 及静态资源外，所有接口都需要请求头：
  `X-Auth-Token: <token>`（兼容 `Authorization: Bearer <token>`；云网关会覆盖 `Authorization`，故优先用前者）。
- **第一个注册的用户自动成为管理员（admin）**，之后注册的都是普通用户（user）。
- 账号被禁用或删除后，已签发的 token 会立即失效（中间件每次请求都会校验账号存在且启用）。
- token 携带 `tv`（`token_version`）：自助改密、管理员重置密码、禁用账号都会递增该版本号，使**所有旧 token 立即失效**；自助改密接口会返回当前会话的新 token，其它设备需重新登录。
- 注册用户名要求：3~32 位，仅支持中文、字母、数字、下划线和连字符；密码要求：≥ 10 位，且同时包含字母和数字。
- 是否开放公开注册由管理员配置 `allow_register` 运行时控制（默认取 `ALLOW_REGISTER`）；关闭时注册接口返回 403。
- 限流：注册按 IP / 小时、登录尝试按 IP+用户名 / 15 分钟、对话按用户 / 分钟；超限返回 **429** 并带 `Retry-After` 响应头（提示等待秒数）。
- 管理员专属：`/config`、`/audit-logs`（全量/筛选/清理）、`/admin/users`、`/usage`（全站）。
- 数据按 `user_id` 隔离：会话、消息、记忆、文档、上传文件、个人 API Key、个人偏好都只能访问自己的；访问他人资源返回 404。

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
| GET | `/auth/config` | 公开配置 `{"allow_register": true}`，登录页据此决定是否显示注册入口 |
| POST | `/auth/register` | `{"username","password"}` → 201 `{"id","username"}` |
| POST | `/auth/login` | `{"username","password"}` → `{"token","username","role"}` |
| GET | `/auth/me` | 当前登录用户 `{"id","username","role"}` |
| PUT | `/auth/password` | `{"old_password","new_password"}` 登录用户自助修改密码（新密码规则同注册） |

### 我的 API Key（BYOK）

每个用户可以在设置页填写自己的 DeepSeek API Key（对话必填）和智谱 API Key（知识库向量检索，可选）；Key 使用 Fernet 加密后存库，接口只返回打码提示（如 `sk-****klmn`），永不返回明文或密文。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api-keys` | 查看自己已配置的 Key 状态（`deepseek` / `zhipu`，打码提示、更新时间） |
| PUT | `/api-keys/deepseek` | `{"api_key": "sk-..."}` 保存或更换 DeepSeek Key |
| DELETE | `/api-keys/deepseek` | 删除 DeepSeek Key |
| PUT | `/api-keys/zhipu` | `{"api_key": "..."}` 保存或更换智谱 Key；返回 `reindexing: true` 并在后台为已有文档/记忆补建向量 |
| DELETE | `/api-keys/zhipu` | 删除智谱 Key（此后知识库降级为关键词检索） |

规则：
- DeepSeek Key：用户自己的优先；管理员未填时可回退平台 `DEEPSEEK_API_KEY`；普通用户未填时聊天返回 400。
- 智谱 Key：用户自己的优先；管理员未填时可回退平台 `ZHIPU_API_KEY`；普通用户未填且 `REQUIRE_USER_ZHIPU_KEY=1` 时，知识库/记忆自动降级为关键词检索（不消耗平台 embedding 额度）。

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
| POST | `/documents/upload` | 表单字段 `file`；仅支持 `.pdf .csv .txt .md`，默认最大 10MB（超出 `max_upload_mb` 返回 413 JSON）；文件存到 `storage/uploads/<user_id>/<uuid>.<ext>` |
| GET | `/documents/<id>` | 文档详情（含正文） |
| PUT | `/documents/<id>` | `{"title","content"}` 更新并重建向量 |
| DELETE | `/documents/<id>` | 删除文档、向量和上传的物理文件 |

语义检索（Chroma）不可用时自动降级为关键词检索（`knowledge.py`）；文档向量按 `doc_id` 建索引，记忆向量按 `memory_id` 建索引，同名文档不会互相覆盖。

配额（管理员可在 `/config` 热更新）：单用户文档数量上限 `max_documents_per_user`、单文件上传大小 `max_upload_mb`、单文档字符上限 `max_document_chars`（0 表示不限制）。新增/上传/更新超限时分别返回 403（文档数）/ 413（文件大小）/ 400（字符数），并给出明确提示。

### 插件与工具

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/plugin-store` | 插件目录 + 安装/启用状态 + 配置 |
| POST | `/plugin-store/<plugin_id>/install` | 安装并启用 |
| POST | `/plugin-store/<plugin_id>/config` | `{"config": {...}}` 保存配置 |
| DELETE | `/plugin-store/<plugin_id>` | 停用插件 |

聊天时启用的插件 + MCP 工具会绑定给模型，走 LangGraph ReAct 循环（最多 `MAX_TOOL_ROUNDS` 轮；未知工具 / 工具异常会转成错误文本回传模型，不中断请求）。

### 个人偏好设置（每个用户独立）

未设置的项目（`null`）沿用平台默认；个人覆盖项只影响自己的对话。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/settings/me` | 返回 `{"overrides": {...}, "effective": {...}, "defaults": {...}}` |
| PUT | `/settings/me` | 部分更新个人覆盖项：`temperature`、`max_tokens`、`system_prompt`、`auto_memory`；传 `null`（`system_prompt` 传空串）表示清除覆盖、回退平台默认 |
| DELETE | `/settings/me` | 清空自己的全部覆盖项，恢复平台默认 |

校验规则与平台配置一致（`temperature` 0~2、`max_tokens` 1~8192、`system_prompt` ≤ 4000 字、`auto_memory` 布尔或 `null`）；先整体校验再写入，任一项非法返回 400 且不写入。对话时实际生效值：`temperature` / `max_tokens` 绑定到模型请求，`system_prompt` 作为系统人设，`auto_memory` 控制后台记忆提取；`moderation_llm` 等平台开关仍仅管理员可改。

### 配置（仅管理员）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/config` | 读取当前全部设置 |
| PUT | `/config` | 部分更新；先整体校验再一次性写入，任一项非法返回 400 且不写入 |

可配置项：

| 键 | 默认 | 说明 |
|---|---|---|
| `auto_memory` | `true` | 平台默认：是否自动提取长期记忆 |
| `temperature` | `0.7` | 平台默认：采样温度，0 ~ 2 |
| `max_tokens` | `4096` | 平台默认：单次回复最大输出 token，1 ~ 8192（实际绑定到模型请求） |
| `system_prompt` | 空 | 平台默认：全局系统提示词 / 人设 |
| `moderation_llm` | `false` | 是否启用 LLM 细粒度内容审核 |
| `allow_register` | `true` | 是否开放公开注册（实时生效，无需重启） |
| `register_limit_per_hour` | `5` | 同一 IP 每小时最多注册次数，0 ~ 1000（0 不限制） |
| `login_limit_per_15min` | `20` | 同一 IP + 用户名 15 分钟内最多登录尝试次数，0 ~ 1000 |
| `chat_limit_per_minute` | `30` | 每个用户每分钟最多对话次数，0 ~ 1000 |
| `max_documents_per_user` | `50` | 单用户文档数量上限，0 ~ 100000（0 不限制） |
| `max_upload_mb` | `10` | 单文件上传大小上限（MB），1 ~ 100 |
| `max_document_chars` | `200000` | 单文档字符数上限，0 ~ 5000000（0 不限制） |
| `audit_retention_days` | `30` | 审计日志按天保留；`0` 关闭按天清理 |
| `audit_max_rows` | `5000` | 审计日志最多保留条数；`0` 不限制 |

平台默认值变化时，未设置个人覆盖项的用户会自动跟随；已设置的个人覆盖项保持不变（可用 `DELETE /settings/me` 恢复默认）。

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
| GET | `/admin/users` | 用户列表，含 `is_active`、`created_at`、`conversation_count`、`document_count`、`memory_count` |
| POST | `/admin/users` | 创建账号：`{"username","password","role"}`（`role` 为 `user` 或 `admin`，不受开放注册开关影响） |
| PUT | `/admin/users/<id>` | 部分更新：`is_active`（启用/禁用）、`role`（调整角色）、`password`（重置密码）；先整体校验再写入 |
| DELETE | `/admin/users/<id>` | 彻底删除用户及其会话/消息/记忆/文档/上传文件/向量/审计/用量/Key/偏好；不能删除自己 |

保护规则：管理员不能禁用、降级或删除自己；系统至少保留一个启用的管理员；被禁用或删除的账号登录与已签发 token 立即失效。

### 数据备份与恢复（仅管理员）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/admin/backup` | 导出备份 zip：`manifest.json`（格式版本、导出时间、各表条数）+ `llmops.db`（SQLite 在线备份快照）+ `uploads/` + `chroma/` |
| POST | `/admin/backup/restore` | 上传备份 zip（multipart 字段 `file`）恢复数据：先校验（zip 结构 / 路径穿越 / 数据库完整性 / 至少一个启用的管理员），再把当前数据另存为 `storage/backups/pre-restore-<时间>.zip`（保留最近 5 份），最后替换数据并执行幂等迁移 |

恢复成功后返回 `{"ok": true, "counts": {...}, "pre_restore_backup": "pre-restore-....zip", "chroma_restored": true}`；若备份包内没有启用管理员、缺表、损坏或来自更高版本会返回 400 且不改动现有数据。恢复后如登录失效请重新登录。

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
- 上传限制：仅 `.pdf/.csv/.txt/.md`；默认单文件 10MB（`max_upload_mb` 可调，应用层硬上限 100MB），按用户子目录 + UUID 存储，删除文档时清理物理文件。
- 删除用户会级联清理其全部业务数据、上传目录与向量库记录。
- 用户 API Key 用 Fernet 加密存储，密钥来自 `API_KEY_ENCRYPTION_KEY`（未配置时由 `SECRET_KEY` 派生）；接口与日志都不输出明文。
- 限流为单进程内存滑动窗口实现（waitress 单进程多线程下共享同一份计数；多 worker 部署时每个进程独立计数）；部署在网关/反向代理后如需按真实客户端 IP 限流，请设 `TRUST_PROXY=1` 并确保代理会覆盖 `X-Forwarded-For`。
- 数据备份：管理员可在「设置 → 数据备份与恢复」导出 zip（数据库一致性快照 + 上传文件 + 向量库）。恢复前会先校验备份包并自动保留一份当前数据（`storage/backups/pre-restore-*.zip`，最近 5 份），备份包里没有启用管理员时拒绝恢复，避免把自己锁在外面。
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
