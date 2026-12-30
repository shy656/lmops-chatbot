# llmops

基于 DeepSeek API 的聊天机器人服务，采用分层架构（handler → service）+ `injector` 依赖注入。

## 目录结构

```
llmops/
├── app.py                     # 项目入口
├── app/http/app.py            # 构建 Flask 应用（injector 装配）
├── config/settings.py         # 配置（读取 .env）
├── internal/
│   ├── extension/app_module.py  # 依赖注入模块（DeepSeek/OpenAI 客户端）
│   ├── handler/chat_handler.py  # 控制器：解析请求、返回响应
│   ├── router/router.py         # 路由注册
│   ├── schema/chat_schema.py    # 请求/响应数据结构
│   └── service/chat_service.py  # 业务逻辑：调用 DeepSeek API
└── requirements.txt
```

## 安装

```bash
# 在虚拟环境 env 中
pip install -r requirements.txt
```

## 配置

复制 `.env.example` 为 `.env`，填入你的 DeepSeek API Key：

```bash
cp .env.example .env
# 然后编辑 .env，设置 DEEPSEEK_API_KEY=sk-...
```

## 运行

```bash
python app.py
# 或
python -m app.http.app
```

服务默认监听 `http://127.0.0.1:5000`。

## API

### GET /ping

健康检查。

```
GET /ping  ->  {"ping": "pong"}
```

### POST /chat —— 非流式对话

请求体：

```json
{
  "message": "你好，介绍一下你自己",
  "history": [
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."}
  ],
  "system": "你是一个乐于助人的助手（可选）"
}
```

- `message`（必填）：用户本次输入
- `history`（可选）：之前的对话历史，供多轮对话上下文使用
- `system`（可选）：系统提示词

响应：

```json
{
  "reply": "……",
  "model": "deepseek-chat",
  "finish_reason": "stop",
  "usage": {"prompt_tokens": 12, "completion_tokens": 45, "total_tokens": 57}
}
```

curl 示例：

```bash
curl -X POST http://127.0.0.1:5000/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "用一句话解释什么是依赖注入"}'
```

### POST /chat/stream —— SSE 流式对话

请求体同 `/chat`。响应为 `text/event-stream`，逐段返回文本增量，以 `[DONE]` 结束：

```
data: {"delta": "依赖注入"}
data: {"delta": "是指……"}

data: [DONE]
```
