"""数据管理控制器：会话、长期记忆、知识库、插件开关、用户管理（按 user_id 隔离）。"""

import json
import logging
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from flask import Response, jsonify, request
from injector import inject

from config.settings import Settings
from internal.schedule.audit_cleanup import cleanup_now
from internal.service import backup_service, key_vault, plugin_catalog, storage
from internal.service.auth_service import AuthService
from internal.service.config_service import ConfigService, document_quotas
from internal.service.loaders import ALLOWED_EXTENSIONS, UPLOAD_DIR, load_file_to_text
from internal.service.rag_service import RagService
from internal.service.usage import price_info

logger = logging.getLogger(__name__)


@inject
@dataclass
class DataHandler:
    """数据管理控制器。"""

    rag_service: RagService
    config_service: ConfigService
    auth_service: AuthService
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

    def _quota_exceeded(self, user_id: int):
        """检查单用户文档数量配额；超限返回 (响应, 状态码)，否则返回 None。"""
        limit = document_quotas()["max_documents_per_user"]
        if limit and storage.count_documents(user_id) >= limit:
            return jsonify({
                "error": f"文档数量已达上限（{limit} 篇），请删除部分文档或联系管理员调整配额"
            }), 403
        return None

    @staticmethod
    def _content_too_long(content: str):
        """检查单文档字符上限；超限返回 (响应, 状态码)，否则返回 None。"""
        limit = document_quotas()["max_document_chars"]
        if limit and len(content) > limit:
            return jsonify({
                "error": f"文档内容过长（{len(content)} 字符），单文档上限为 {limit} 字符"
            }), 400
        return None

    def add_document(self):
        data = request.get_json(force=True, silent=True) or {}
        title = (data.get("title") or "").strip() or "未命名文档"
        content = (data.get("content") or "").strip()
        if not content:
            return jsonify({"error": "content 不能为空"}), 400
        exceeded = self._quota_exceeded(request.user_id)
        if exceeded:
            return exceeded
        too_long = self._content_too_long(content)
        if too_long:
            return too_long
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
        too_long = self._content_too_long(new_content)
        if too_long:
            return too_long
        storage.update_document(doc_id, request.user_id, new_title, new_content)
        self.rag_service.update_document(request.user_id, doc_id, new_title, new_content, old_title=doc["title"])
        return jsonify({"ok": True})

    def upload_document(self):
        """上传文件：用加载器解析成文字后入库（SQLite + 向量库），并校验配额。"""
        file = request.files.get("file")
        if not file or not file.filename:
            return jsonify({"error": "没有上传文件"}), 400

        filename = Path(file.filename).name
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            allowed = "、".join(sorted(ALLOWED_EXTENSIONS))
            return jsonify({"error": f"不支持的文件类型，仅支持：{allowed}"}), 400

        exceeded = self._quota_exceeded(request.user_id)
        if exceeded:
            return exceeded

        # 每个用户独立目录 + uuid 文件名：避免路径穿越、同名覆盖，也方便按用户清理
        user_dir = UPLOAD_DIR / str(request.user_id)
        user_dir.mkdir(parents=True, exist_ok=True)
        path = user_dir / f"{uuid4().hex}{ext}"
        file.save(str(path))

        # 运行时上传大小上限（管理员可在设置页调整；Flask 另有一层 100MB 硬上限）
        max_upload_mb = document_quotas()["max_upload_mb"]
        size = path.stat().st_size
        if size > max_upload_mb * 1024 * 1024:
            path.unlink(missing_ok=True)
            return jsonify({"error": f"上传文件过大，最大 {max_upload_mb}MB"}), 413

        try:
            text = load_file_to_text(path)
        except Exception as e:
            path.unlink(missing_ok=True)
            return jsonify({"error": f"文件解析失败: {e}"}), 400
        if not text.strip():
            path.unlink(missing_ok=True)
            return jsonify({"error": "文件内容为空或无法解析"}), 400
        too_long = self._content_too_long(text)
        if too_long:
            path.unlink(missing_ok=True)
            return too_long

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
        if not isinstance(data, dict):
            return jsonify({"error": "请求体必须是 JSON 对象"}), 400
        try:
            self.config_service.update(data)
        except (ValueError, TypeError) as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})

    # ---------- 个人偏好设置（每个用户独立；未设置项沿用平台默认） ----------
    def get_my_settings(self):
        return jsonify(self.config_service.get_personal(request.user_id))

    def update_my_settings(self):
        data = request.get_json(force=True, silent=True) or {}
        try:
            self.config_service.update_personal(request.user_id, data)
        except (ValueError, TypeError) as e:
            return jsonify({"error": str(e)}), 400
        return jsonify(self.config_service.get_personal(request.user_id))

    def reset_my_settings(self):
        self.config_service.reset_personal(request.user_id)
        return jsonify(self.config_service.get_personal(request.user_id))

    # ---------- 用户管理（管理员） ----------
    def list_users(self):
        return jsonify(storage.list_users())

    def create_user(self):
        """管理员直接创建账号（可指定管理员/普通用户，不受公开注册开关影响）。"""
        data = request.get_json(force=True, silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"error": "请求体必须是 JSON 对象"}), 400
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        role = (data.get("role") or "user").strip()
        try:
            user_id = self.auth_service.create_user(username, password, role)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"id": user_id, "username": username, "role": role}), 201

    def update_user(self, user_id):
        """管理员编辑用户：启用/禁用、调整角色、重置密码；不能禁用/降级自己。"""
        target = storage.get_user_by_id(user_id)
        if not target:
            return jsonify({"error": "用户不存在"}), 404
        data = request.get_json(force=True, silent=True) or {}
        if not isinstance(data, dict):
            return jsonify({"error": "请求体必须是 JSON 对象"}), 400

        new_active = target.get("is_active", 1)
        new_role = target["role"]
        new_password_hash = None

        # 先全量校验，再统一写入，避免半更新
        if "is_active" in data:
            if not isinstance(data["is_active"], bool):
                return jsonify({"error": "is_active 需为布尔值"}), 400
            new_active = 1 if data["is_active"] else 0
            if user_id == request.user_id and not new_active:
                return jsonify({"error": "不能禁用自己"}), 400
        if "role" in data:
            role = str(data["role"] or "").strip()
            if role not in ("admin", "user"):
                return jsonify({"error": "role 只能是 admin 或 user"}), 400
            new_role = role
            if user_id == request.user_id and role != target["role"]:
                return jsonify({"error": "不能修改自己的角色"}), 400
        if data.get("password"):
            try:
                self.auth_service.validate_password(data["password"])
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
            new_password_hash = self.auth_service.hash_password(data["password"])

        losing_admin = target["role"] == "admin" and (new_role != "admin" or not new_active)
        if losing_admin and storage.count_active_admins(exclude_user_id=user_id) < 1:
            return jsonify({"error": "至少需要保留一个启用的管理员账号"}), 400

        if new_active != target.get("is_active", 1):
            storage.set_user_active(user_id, bool(new_active))
        if new_role != target["role"]:
            storage.set_user_role(user_id, new_role)
        if new_password_hash:
            storage.update_user_password(user_id, new_password_hash)
        return jsonify({"ok": True, "user": {
            "id": user_id,
            "username": target["username"],
            "role": new_role,
            "is_active": bool(new_active),
        }})

    def delete_user(self, user_id):
        """彻底删除用户：会话/消息/记忆/文档/审计/用量/Key/偏好 + 上传文件 + 向量。"""
        if user_id == request.user_id:
            return jsonify({"error": "不能删除自己"}), 400
        target = storage.get_user_by_id(user_id)
        if not target:
            return jsonify({"error": "用户不存在"}), 404
        if not target.get("is_active", 1):
            pass  # 禁用的账号同样允许删除
        try:
            self.rag_service.delete_user_vectors(user_id)
        except Exception:
            logger.exception("删除用户向量失败（user_id=%s）", user_id)
        user_dir = (UPLOAD_DIR / str(user_id)).resolve()
        if user_dir.exists() and UPLOAD_DIR.resolve() in user_dir.parents:
            shutil.rmtree(user_dir, ignore_errors=True)
        storage.delete_user(user_id)
        return jsonify({"ok": True})

    # ---------- 数据备份与恢复（管理员） ----------
    def download_backup(self):
        """把当前全部数据（数据库 + 上传文件 + 向量库）打成 zip 下载。"""
        try:
            path = backup_service.export_backup()
        except Exception:
            logger.exception("导出数据备份失败")
            return jsonify({"error": "导出备份失败，请查看服务日志"}), 500
        filename = f"llmops-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
        size = path.stat().st_size

        def _stream():
            # 边读边发，发完再删临时文件：避免把整个备份读进内存，
            # 也避免 Windows 下文件仍被占用时删除失败
            try:
                with open(path, "rb") as f:
                    while chunk := f.read(64 * 1024):
                        yield chunk
            finally:
                path.unlink(missing_ok=True)

        resp = Response(_stream(), mimetype="application/zip")
        resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        resp.headers["Content-Length"] = str(size)
        return resp

    def restore_backup(self):
        """上传备份 zip 并恢复（会覆盖当前全部数据；恢复前自动在服务端留一份当前数据）。"""
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify({"error": "请选择备份文件（zip）"}), 400
        # 先释放当前进程里的向量库客户端，尽量避免恢复时文件被占用
        self.rag_service.reset_store()
        try:
            result = backup_service.restore_backup_stream(upload.stream)
        except backup_service.BackupError as e:
            return jsonify({"error": str(e)}), 400
        except Exception:
            logger.exception("恢复数据备份失败")
            return jsonify({"error": "恢复备份失败，请查看服务日志"}), 500
        finally:
            self.rag_service.reset_store()
        return jsonify({"ok": True, **result})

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

    # ---------- 用户 API Key（BYOK：每个用户管理自己的 Key） ----------
    API_KEY_PROVIDERS = {
        "deepseek": "DeepSeek（对话，必填）",
        "zhipu": "智谱（知识库向量检索，可选）",
    }

    def list_api_keys(self):
        """查看自己已配置的 API Key 状态（只返回打码提示，永不返回密文/明文）。"""
        existing = {row["provider"]: row for row in storage.list_user_api_keys(request.user_id)}
        providers = {}
        for provider, label in self.API_KEY_PROVIDERS.items():
            row = existing.get(provider)
            providers[provider] = {
                "label": label,
                "configured": bool(row),
                "hint": row["key_hint"] if row else None,
                "updated_at": row["updated_at"] if row else None,
            }
        return jsonify({"providers": providers})

    def set_api_key(self, provider):
        """保存/更换自己的 API Key（加密存储，响应只回打码提示）。"""
        provider = (provider or "").strip().lower()
        if provider not in self.API_KEY_PROVIDERS:
            return jsonify({"error": "不支持的 API Key 类型"}), 400
        data = request.get_json(force=True, silent=True) or {}
        try:
            raw_key = key_vault.validate_api_key(data.get("api_key", ""))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        ciphertext = key_vault.encrypt_api_key(raw_key)
        hint = key_vault.mask_api_key(raw_key)
        storage.set_user_api_key(request.user_id, provider, ciphertext, hint)
        payload = {
            "ok": True,
            "provider": provider,
            "configured": True,
            "hint": hint,
        }
        if provider == "zhipu":
            # 保存智谱 Key 后，把该用户已有的文档/记忆补建向量（后台执行，不阻塞响应）
            payload["reindexing"] = True
            user_id = request.user_id
            threading.Thread(
                target=self._reindex_user_safely, args=(user_id,), daemon=True
            ).start()
        return jsonify(payload)

    def _reindex_user_safely(self, user_id: int):
        """后台为某个用户重建向量索引；异常只记日志，不影响接口。"""
        try:
            stats = self.rag_service.reindex_user(user_id)
            logger.info("用户 %s 向量重建完成：%s", user_id, stats)
        except Exception:
            logger.exception("用户 %s 向量重建失败", user_id)

    def delete_api_key(self, provider):
        """删除自己的 API Key。"""
        provider = (provider or "").strip().lower()
        if provider not in self.API_KEY_PROVIDERS:
            return jsonify({"error": "不支持的 API Key 类型"}), 400
        deleted = storage.delete_user_api_key(request.user_id, provider)
        return jsonify({"ok": True, "provider": provider, "configured": False, "deleted": deleted})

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
