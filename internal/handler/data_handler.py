"""数据管理控制器：会话、长期记忆、知识库、插件开关、用户管理（按 user_id 隔离）。"""

import json
from dataclasses import dataclass
from pathlib import Path

from uuid import uuid4

from flask import jsonify, request
from injector import inject

from config.settings import Settings
from internal.schedule.audit_cleanup import cleanup_now
from internal.service import plugin_catalog, storage
from internal.service.config_service import ConfigService
from internal.service.loaders import ALLOWED_EXTENSIONS, UPLOAD_DIR, load_file_to_text
from internal.service.rag_service import RagService
from internal.service.usage import price_info


@inject
@dataclass
class DataHandler:
    """数据管理控制器。"""

    rag_service: RagService
    config_service: ConfigService
    settings: Settings

    # ---------- 会话 ----------
    def list_conversations(self):
        return self._paginate(
            lambda **kw: storage.list_conversations(request.user_id, **kw),
            lambda: storage.count_conversations(request.user_id),
        )

    def create_conversation(self):
        conv_id = storage.create_conversation(request.user_id)
        return jsonify({"id": conv_id, "title": "新对话"})

    def get_conversation(self, conv_id):
        conv = storage.get_conversation(conv_id, request.user_id)
        if not conv:
            return jsonify({"error": "会话不存在"}), 404
        return jsonify(conv)

    def delete_conversation(self, conv_id):
        if not storage.delete_conversation(conv_id, request.user_id):
            return jsonify({"error": "会话不存在"}), 404
        return jsonify({"ok": True})

    def delete_message(self, conv_id, message_id):
        if not storage.get_conversation(conv_id, request.user_id):
            return jsonify({"error": "会话不存在"}), 404
        storage.delete_message(conv_id, message_id)
        return jsonify({"ok": True})

    # ---------- 记忆 ----------
    def list_memories(self):
        return self._paginate(
            lambda **kw: storage.list_memories(request.user_id, **kw),
            lambda: storage.count_memories(request.user_id),
        )

    def add_memory(self):
        data = request.get_json(force=True, silent=True) or {}
        content = (data.get("content") or "").strip()
        if not content:
            return jsonify({"error": "content 不能为空"}), 400
        mem_id = storage.upsert_memory(request.user_id, content)
        self.rag_service.add_memory(request.user_id, content, mem_id)
        return jsonify({"ok": True})

    def delete_memory(self, mem_id):
        mem = storage.get_memory(mem_id, request.user_id)
        if not mem:
            return jsonify({"error": "记忆不存在"}), 404
        storage.delete_memory(mem_id, request.user_id)
        self.rag_service.delete_memory(request.user_id, mem["content"], mem_id)
        return jsonify({"ok": True})

    # ---------- 知识库 ----------
    def list_documents(self):
        return self._paginate(
            lambda **kw: storage.list_documents(request.user_id, **kw),
            lambda: storage.count_documents(request.user_id),
        )

    def add_document(self):
        data = request.get_json(force=True, silent=True) or {}
        title = (data.get("title") or "").strip() or "未命名文档"
        content = (data.get("content") or "").strip()
        if not content:
            return jsonify({"error": "content 不能为空"}), 400
        doc_id = storage.add_document(request.user_id, title, content)
        self.rag_service.add_document(request.user_id, doc_id, title, content)
        return jsonify({"id": doc_id})

    def delete_document(self, doc_id):
        doc = storage.get_document(doc_id, request.user_id)
        if not doc:
            return jsonify({"error": "文档不存在"}), 404
        storage.delete_document(doc_id, request.user_id)
        self.rag_service.delete_document(request.user_id, doc_id, title=doc["title"])
        self._remove_upload(doc.get("file_path"))
        return jsonify({"ok": True})

    @staticmethod
    def _remove_upload(file_path):
        """清理上传的物理文件（仅允许删除 uploads 目录内的文件）。"""
        if not file_path:
            return
        try:
            p = Path(file_path).resolve()
            if UPLOAD_DIR.resolve() in p.parents:
                p.unlink(missing_ok=True)
        except OSError:
            pass

    def get_document(self, doc_id):
        doc = storage.get_document(doc_id, request.user_id)
        if not doc:
            return jsonify({"error": "文档不存在"}), 404
        return jsonify(doc)

    def update_document(self, doc_id):
        doc = storage.get_document(doc_id, request.user_id)
        if not doc:
            return jsonify({"error": "文档不存在"}), 404
        data = request.get_json(force=True, silent=True) or {}
        new_title = (data.get("title") or "").strip() or doc["title"]
        new_content = (data.get("content") or "").strip()
        if not new_content:
            return jsonify({"error": "content 不能为空"}), 400
        storage.update_document(doc_id, request.user_id, new_title, new_content)
        self.rag_service.update_document(request.user_id, doc_id, new_title, new_content, old_title=doc["title"])
        return jsonify({"ok": True})

    def upload_document(self):
        """上传文件：用加载器解析成文字后入库（SQLite + 向量库）。"""
        file = request.files.get("file")
        if not file or not file.filename:
            return jsonify({"error": "没有上传文件"}), 400

        filename = Path(file.filename).name
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            allowed = "、".join(sorted(ALLOWED_EXTENSIONS))
            return jsonify({"error": f"不支持的文件类型，仅支持：{allowed}"}), 400

        # 每个用户独立目录 + uuid 文件名：避免路径穿越、同名覆盖，也方便按用户清理
        user_dir = UPLOAD_DIR / str(request.user_id)
        user_dir.mkdir(parents=True, exist_ok=True)
        path = user_dir / f"{uuid4().hex}{ext}"
        file.save(str(path))

        try:
            text = load_file_to_text(path)
        except Exception as e:
            path.unlink(missing_ok=True)
            return jsonify({"error": f"文件解析失败: {e}"}), 400
        if not text.strip():
            path.unlink(missing_ok=True)
            return jsonify({"error": "文件内容为空或无法解析"}), 400

        doc_id = storage.add_document(request.user_id, filename, text, file_path=str(path))
        self.rag_service.add_document(request.user_id, doc_id, filename, text)
        return jsonify({"id": doc_id, "title": filename, "chars": len(text)})

    # ---------- 插件中心 ----------
    def list_plugin_store(self):
        installed = {p["name"]: p for p in storage.list_plugins()}
        result = []
        for item in plugin_catalog.PLUGIN_CATALOG:
            pid = item["id"]
            p = installed.get(pid)
            enabled = bool(p["enabled"]) if p else False
            config = {}
            if p and p.get("config"):
                try:
                    config = json.loads(p["config"])
                except (json.JSONDecodeError, TypeError):
                    config = {}
            result.append({
                "id": pid, "name": item["name"], "description": item["description"],
                "category": item["category"], "icon": item["icon"],
                "type": item.get("type", "builtin"), "config_schema": item.get("config_schema", {}),
                "enabled": enabled, "config": config,
            })
        return jsonify(result)

    def install_plugin(self, plugin_id):
        item = plugin_catalog.get_catalog_item(plugin_id)
        if not item:
            return jsonify({"error": "插件不存在"}), 404
        storage.upsert_plugin(plugin_id, True, "{}")
        return jsonify({"ok": True})

    def uninstall_plugin(self, plugin_id):
        storage.set_plugin(plugin_id, False)
        return jsonify({"ok": True})

    def save_plugin_config(self, plugin_id):
        item = plugin_catalog.get_catalog_item(plugin_id)
        if not item:
            return jsonify({"error": "插件不存在"}), 404
        data = request.get_json(force=True, silent=True) or {}
        config = data.get("config", {})
        current = next((p for p in storage.list_plugins() if p["name"] == plugin_id), None)
        enabled = bool(current["enabled"]) if current else True
        storage.upsert_plugin(plugin_id, enabled, json.dumps(config))
        return jsonify({"ok": True})

    # ---------- 配置 ----------
    def get_config(self):
        return jsonify(self.config_service.get_all())

    def update_config(self):
        data = request.get_json(force=True, silent=True) or {}
        try:
            self.config_service.update(data)
        except (ValueError, TypeError) as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})

    # ---------- 用户管理（管理员） ----------
    def list_users(self):
        return jsonify(storage.list_users())

    def delete_user(self, user_id):
        if user_id == request.user_id:
            return jsonify({"error": "不能删除自己"}), 400
        storage.delete_user(user_id)
        return jsonify({"ok": True})

    # ---------- 审计日志（管理员看全部并按用户筛选；登录用户只能看自己的） ----------
    def list_audit_logs(self):
        limit, offset, error = self._parse_page()
        if error:
            return error
        raw_uid = request.args.get("user_id")
        user_id = None
        if raw_uid not in (None, ""):
            try:
                user_id = int(raw_uid)
            except (TypeError, ValueError):
                return jsonify({"error": "user_id 必须是整数"}), 400
        items, total = storage.list_audit_logs(
            user_id=user_id, limit=limit, offset=offset, include_deleted=True
        )
        return jsonify({"items": items, "total": total, "limit": limit, "offset": offset})

    def list_my_audit_logs(self):
        """普通用户查看自己的调用记录（只返回自己且未被自己删除的记录）。"""
        limit, offset, error = self._parse_page()
        if error:
            return error
        items, total = storage.list_audit_logs(
            user_id=request.user_id, limit=limit, offset=offset, include_deleted=False
        )
        return jsonify({"items": items, "total": total, "limit": limit, "offset": offset})

    def delete_audit_log(self, log_id):
        """删除审计记录：管理员硬删除（双方都不可见）；普通用户只能软删自己的（仅自己列表隐藏，管理员仍可见）。"""
        log = storage.get_audit_log(log_id)
        if not log:
            return jsonify({"error": "记录不存在"}), 404
        user = storage.get_user_by_id(request.user_id)
        if user and user["role"] == "admin":
            storage.delete_audit_log(log_id)
            return jsonify({"ok": True, "deleted": "hard"})
        if log["user_id"] != request.user_id:
            return jsonify({"error": "记录不存在"}), 404
        storage.soft_delete_audit_log(log_id, request.user_id)
        return jsonify({"ok": True, "deleted": "soft"})

    def cleanup_audit_logs(self):
        """管理员手动触发一次审计日志清理（按当前保留策略）。"""
        deleted_by_age, deleted_by_count = cleanup_now()
        return jsonify({
            "deleted_by_age": deleted_by_age,
            "deleted_by_count": deleted_by_count,
            "total_deleted": deleted_by_age + deleted_by_count,
        })

    # ---------- Token 用量与成本 ----------
    def get_my_usage(self):
        """任何登录用户查看自己的 token 用量（只能看自己，忽略传入的 user_id）。"""
        days, error = self._parse_days()
        if error:
            return error
        return jsonify(self._usage_payload(request.user_id, days))

    def get_usage(self):
        """管理员查看用量：默认全站汇总，可按 user_id 筛选，并附每个用户的汇总表。"""
        days, error = self._parse_days()
        if error:
            return error
        raw_uid = request.args.get("user_id")
        user_id = None
        if raw_uid not in (None, ""):
            try:
                user_id = int(raw_uid)
            except (TypeError, ValueError):
                return jsonify({"error": "user_id 必须是整数"}), 400
        payload = self._usage_payload(user_id, days)
        payload["by_user"] = storage.get_usage_by_user(days)
        return jsonify(payload)

    def _usage_payload(self, user_id, days):
        return {
            "days": days,
            "summary": storage.get_usage_summary(user_id=user_id, since_days=days),
            "by_day": storage.get_usage_by_day(user_id=user_id, days=days),
            "by_kind": storage.get_usage_by_kind(user_id=user_id, since_days=days),
            "pricing": price_info(self.settings),
        }

    @staticmethod
    def _parse_days(default=30):
        try:
            days = int(request.args.get("days", str(default)))
        except (TypeError, ValueError):
            return 0, (jsonify({"error": "days 必须是整数"}), 400)
        if not (1 <= days <= 365):
            return 0, (jsonify({"error": "days 需在 1 ~ 365 之间"}), 400)
        return days, None

    def _paginate(self, list_fn, count_fn):
        """列表接口可选分页。

        不带 limit/offset 时保持原来的数组返回（兼容现有前端）；
        带上任一参数则返回 {"items": [...], "total": N, "limit": L, "offset": O}。
        """
        if "limit" not in request.args and "offset" not in request.args:
            return jsonify(list_fn())
        limit, offset, error = self._parse_page()
        if error:
            return error
        return jsonify({
            "items": list_fn(limit=limit, offset=offset),
            "total": count_fn(),
            "limit": limit,
            "offset": offset,
        })

    @staticmethod
    def _parse_page():
        """解析分页参数：limit 默认 20、范围 1~200；offset 默认 0、不能为负。"""
        try:
            limit = int(request.args.get("limit", 20))
            offset = int(request.args.get("offset", 0))
        except (TypeError, ValueError):
            return 0, 0, (jsonify({"error": "limit/offset 必须是整数"}), 400)
        if not (1 <= limit <= 200):
            return 0, 0, (jsonify({"error": "limit 需在 1 ~ 200 之间"}), 400)
        if offset < 0:
            return 0, 0, (jsonify({"error": "offset 不能为负"}), 400)
        return limit, offset, None
