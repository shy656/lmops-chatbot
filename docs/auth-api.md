# 鉴权模块 API 文档

鉴权方式：JWT（JSON Web Token）。登录后返回 token，之后每个请求带 `Authorization: Bearer <token>`。

## 接口列表

| 方法 | 路径 | 作用 | 需登录 |
|---|---|---|---|
| POST | `/auth/register` | 注册 | 否 |
| POST | `/auth/login` | 登录，返回 token | 否 |
| GET | `/auth/me` | 获取当前用户信息 | 是 |

## 统一约定

- 请求/响应都是 JSON。
- 鉴权头：`Authorization: Bearer <token>`
- 错误响应格式：`{ "error": "错误说明" }`

---

## POST /auth/register —— 注册

请求体：

```json
{ "username": "shuhuayu", "password": "123456" }
```

成功响应（201）：

```json
{ "id": 1, "username": "shuhuayu" }
```

错误：

| 状态码 | 说明 |
|---|---|
| 400 | 用户名或密码为空 / 用户名已存在 |

---

## POST /auth/login —— 登录

请求体：

```json
{ "username": "shuhuayu", "password": "123456" }
```

成功响应（200）：

```json
{ "token": "eyJhbGciOiJIUzI1NiIs...", "username": "shuhuayu" }
```

错误：

| 状态码 | 说明 |
|---|---|
| 400 | 参数缺失 |
| 401 | 用户名或密码错误 |

---

## GET /auth/me —— 当前用户

请求头：

```
Authorization: Bearer <token>
```

成功响应（200）：

```json
{ "id": 1, "username": "shuhuayu" }
```

错误：

| 状态码 | 说明 |
|---|---|
| 401 | 未登录 / token 无效或过期 |
| 404 | 用户不存在 |
