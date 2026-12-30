"""聊天控制器：解析请求、调用服务、返回响应（非流式 + SSE 流式）。"""

import json
import logging
from dataclasses import dataclass

import openai
from flask import Response, jsonify, request
from injector import inject
from langgraph.errors import GraphRecursionError

from internal.schema import ChatRequest
from internal.service import ChatService, MissingApiKeyError, ModerationService, storage
from internal.service.config_service import runtime_limit
from internal.service.rate_limit import limiter

logger = logging.getLogger(__name__)


@inject
@dataclass
class ChatHandler:
    """聊天控制器。"""

    chat_service: ChatService
    moderation_service: ModerationService

    def chat(self):
        """POST /chat —— 非流式对话。"""
        req = self._parse()
        if isinstance(req, tuple):
            return req
        denied = self._check_session(req)
        if denied:
            return denied
        limited = self._rate_limit()
        if limited:
            return limited
        block = self.moderation_service.check_input(req.message, request.user_id)
        if block:
            return jsonify({"error": block}), 400
        try:
            resp = self.chat_service.chat(request.user_id, req.message, req.session_id, req.system)
        except GraphRecursionError:
            logger.warning("Agent 达到最大递归步数，已中止（user_id=%s）", request.user_id)
            return jsonify({"error": "工具调用轮数过多，已中止本次回答"}), 500
        except MissingApiKeyError as e:
            return jsonify({"error": str(e)}), 400
        except RuntimeError as e:
            return jsonify({"error": str(e)}), 500
        except openai.APIStatusError as e:
            return jsonify({"error": e.message}), e.status_code
        except openai.APIConnectionError as e:
            return jsonify({"error": str(e)}), 502
        except Exception as e:
            logger.exception("聊天处理失败（user_id=%s）", request.user_id)
            return jsonify({"error": str(e)}), 500
        return jsonify(resp.to_dict())

    def chat_stream(self):
        """POST /chat/stream —— SSE 流式对话。"""
        req = self._parse()
        if isinstance(req, tuple):
            return req
        denied = self._check_session(req)
        if denied:
            return denied
        limited = self._rate_limit()
        if limited:
            return limited
        block = self.moderation_service.check_input(req.message, request.user_id)
        if block:
            return jsonify({"error": block}), 400

        # 在请求上下文中先把值取好：流式生成器是在请求上下文之外被迭代的，
        # 里面直接访问 request 会报「Working outside of request context」
        user_id = request.user_id
        message = req.message
        session_id = req.session_id
        system = req.system

        def generate():
            try:
                for delta in self.chat_service.chat_stream(user_id, message, session_id, system):
                    yield f"data: {json.dumps({'delta': delta}, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            except GraphRecursionError:
                logger.warning("流式聊天达到最大递归步数，已中止（user_id=%s）", user_id)
                yield f"data: {json.dumps({'error': '工具调用轮数过多，已中止本次回答'}, ensure_ascii=False)}\n\n"
            except MissingApiKeyError as e:
                yield f"data: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"
            except RuntimeError as e:
                yield f"data: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"
            except openai.APIStatusError as e:
                yield f"data: {json.dumps({'error': e.message}, ensure_ascii=False)}\n\n"
            except openai.APIConnectionError as e:
                yield f"data: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"
            except Exception as e:
                logger.exception("流式聊天处理失败（user_id=%s）", user_id)
                yield f"data: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"

        return Response(
            generate(),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @staticmethod
    def _check_session(req):
        """session_id 必须是当前用户自己的会话，否则返回 404（防止越权读写他人会话）。"""
        if req.session_id is None:
            return None
        if not storage.owns_conversation(req.session_id, request.user_id):
            return jsonify({"error": "会话不存在"}), 404
        return None

    @staticmethod
    def _rate_limit():
        """按用户限制对话频率（默认每分钟），超限返回 429 + Retry-After。"""
        allowed, retry = limiter.hit(
            f"chat:{request.user_id}", runtime_limit("chat_limit_per_minute"), 60
        )
        if allowed:
            return None
        resp = jsonify({"error": f"对话过于频繁，请 {retry} 秒后再试"})
        resp.status_code = 429
        resp.headers["Retry-After"] = str(retry)
        return resp

    @staticmethod
    def _parse():
        try:
            data = request.get_json(force=True, silent=True) or {}
            return ChatRequest.from_dict(data)
        except (KeyError, TypeError, ValueError) as e:
            return jsonify({"error": f"请求体不合法: {e}"}), 400
