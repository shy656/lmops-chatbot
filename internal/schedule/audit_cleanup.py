"""审计日志定期清理：后台守护线程 + 手动触发。

策略存在 settings 表（可在「设置」页热更新）：
- audit_retention_days：删除早于 N 天的记录，默认 30；0 表示不按天数清理
- audit_max_rows：最多保留最近 N 条，默认 5000；0 表示不限制条数
"""

import logging
import threading

from internal.service import storage

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 30
DEFAULT_MAX_ROWS = 5000
# 后台默认每 6 小时检查一次（可用环境变量 AUDIT_CLEANUP_INTERVAL_SECONDS 覆盖）
DEFAULT_INTERVAL_SECONDS = 6 * 3600


def _int_setting(key: str, default: int) -> int:
    """读整数配置，缺失或非法时回退默认值，避免脏配置让清理任务崩溃。"""
    raw = storage.get_setting(key, str(default))
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def cleanup_now() -> tuple[int, int]:
    """按当前保留策略清理一次审计日志，返回 (按天数删除数, 按条数删除数)。"""
    days = _int_setting("audit_retention_days", DEFAULT_RETENTION_DAYS)
    max_rows = _int_setting("audit_max_rows", DEFAULT_MAX_ROWS)
    return storage.cleanup_audit_logs(days, max_rows)


class AuditCleanupScheduler:
    """后台定时清理线程（daemon，随进程退出；重复 start 幂等）。"""

    def __init__(self, interval_seconds: int = DEFAULT_INTERVAL_SECONDS, run_on_start: bool = True):
        self._interval = max(1, int(interval_seconds))
        self._run_on_start = run_on_start
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="audit-cleanup", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()

    def _run(self):
        if self._run_on_start:
            self.run_once()
        while not self._stop_event.wait(self._interval):
            self.run_once()

    def run_once(self) -> tuple[int, int]:
        """执行一次清理；失败只记日志，不影响主流程和后续轮次。"""
        try:
            deleted_by_age, deleted_by_count = cleanup_now()
            if deleted_by_age or deleted_by_count:
                logger.info(
                    "审计日志清理完成：按天数删除 %s 条，按条数上限删除 %s 条",
                    deleted_by_age,
                    deleted_by_count,
                )
            return deleted_by_age, deleted_by_count
        except Exception:
            logger.exception("审计日志定期清理失败")
            return 0, 0
