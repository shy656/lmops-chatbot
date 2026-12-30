from dataclasses import dataclass

from flask import Flask, Blueprint
from injector import inject

from internal.handler import AppHandler, AuthHandler, ChatHandler, DataHandler
from internal.middleware import role_required


@inject
@dataclass
class Router:
    """路由"""
    app_handler: AppHandler
    chat_handler: ChatHandler
    data_handler: DataHandler
    auth_handler: AuthHandler

    def register_router(self, app: Flask):
        """注册路由"""
        bp = Blueprint("llmops", __name__, url_prefix="")

        # 页面 + 健康检查
        bp.add_url_rule("/", view_func=self.app_handler.index)
        bp.add_url_rule("/ping", view_func=self.app_handler.ping)

        # 鉴权
        bp.add_url_rule("/auth/register", view_func=self.auth_handler.register, methods=["POST"])
        bp.add_url_rule("/auth/login", view_func=self.auth_handler.login, methods=["POST"])
        bp.add_url_rule("/auth/me", view_func=self.auth_handler.me)

        # 用户管理（仅管理员）
        bp.add_url_rule("/admin/users", view_func=role_required("admin")(self.data_handler.list_users))
        bp.add_url_rule("/admin/users/<int:user_id>", view_func=role_required("admin")(self.data_handler.delete_user), methods=["DELETE"])

        # 聊天
        bp.add_url_rule("/chat", view_func=self.chat_handler.chat, methods=["POST"])
        bp.add_url_rule("/chat/stream", view_func=self.chat_handler.chat_stream, methods=["POST"])

        # 会话
        bp.add_url_rule("/conversations", view_func=self.data_handler.list_conversations)
        bp.add_url_rule("/conversations", view_func=self.data_handler.create_conversation, methods=["POST"])
        bp.add_url_rule("/conversations/<int:conv_id>", view_func=self.data_handler.get_conversation)
        bp.add_url_rule("/conversations/<int:conv_id>", view_func=self.data_handler.delete_conversation, methods=["DELETE"])
        bp.add_url_rule("/conversations/<int:conv_id>/messages/<int:message_id>", view_func=self.data_handler.delete_message, methods=["DELETE"])

        # 记忆
        bp.add_url_rule("/memories", view_func=self.data_handler.list_memories)
        bp.add_url_rule("/memories", view_func=self.data_handler.add_memory, methods=["POST"])
        bp.add_url_rule("/memories/<int:mem_id>", view_func=self.data_handler.delete_memory, methods=["DELETE"])

        # 知识库
        bp.add_url_rule("/documents", view_func=self.data_handler.list_documents)
        bp.add_url_rule("/documents", view_func=self.data_handler.add_document, methods=["POST"])
        bp.add_url_rule("/documents/upload", view_func=self.data_handler.upload_document, methods=["POST"])
        bp.add_url_rule("/documents/<int:doc_id>", view_func=self.data_handler.get_document)
        bp.add_url_rule("/documents/<int:doc_id>", view_func=self.data_handler.update_document, methods=["PUT"])
        bp.add_url_rule("/documents/<int:doc_id>", view_func=self.data_handler.delete_document, methods=["DELETE"])

        # 插件中心
        bp.add_url_rule("/plugin-store", view_func=self.data_handler.list_plugin_store)
        bp.add_url_rule("/plugin-store/<plugin_id>/install", view_func=self.data_handler.install_plugin, methods=["POST"])
        bp.add_url_rule("/plugin-store/<plugin_id>/config", view_func=self.data_handler.save_plugin_config, methods=["POST"])
        bp.add_url_rule("/plugin-store/<plugin_id>", view_func=self.data_handler.uninstall_plugin, methods=["DELETE"])

        # 配置（仅管理员）
        bp.add_url_rule("/config", view_func=role_required("admin")(self.data_handler.get_config))
        bp.add_url_rule("/config", view_func=role_required("admin")(self.data_handler.update_config), methods=["PUT"])

        # 审计日志：管理员可看全部并按用户筛选；登录用户可看自己的记录
        bp.add_url_rule("/audit-logs", view_func=role_required("admin")(self.data_handler.list_audit_logs))
        bp.add_url_rule("/audit-logs/me", view_func=self.data_handler.list_my_audit_logs)
        bp.add_url_rule("/audit-logs/<int:log_id>", view_func=self.data_handler.delete_audit_log, methods=["DELETE"])
        bp.add_url_rule("/audit-logs/cleanup", view_func=role_required("admin")(self.data_handler.cleanup_audit_logs), methods=["POST"])

        # Token 用量与成本：登录用户看自己的；管理员看全站并按用户拆分
        bp.add_url_rule("/usage/me", view_func=self.data_handler.get_my_usage)
        bp.add_url_rule("/usage", view_func=role_required("admin")(self.data_handler.get_usage))

        app.register_blueprint(bp)
