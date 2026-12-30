import logging
import os
from pathlib import Path

from flask import jsonify
from injector import Injector

from internal.extension import AppModule
from internal.middleware import authenticate
from internal.router import Router
from internal.schedule import AuditCleanupScheduler
from internal.server import Http
from internal.service import storage
from internal.service.bootstrap import ensure_bootstrap_users
from internal.service.loaders import HARD_UPLOAD_LIMIT_BYTES

# 统一日志格式：启动终端/日志文件里能看到异常堆栈，排查问题有据可依
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

# 项目根目录（app/http/app.py 的上两级）
BASE_DIR = Path(__file__).resolve().parents[2]

# 初始化数据库（建表 + 默认插件）
storage.init_db()

# 按环境变量预置管理员 / 演示账号（本地默认不配置则不执行）
ensure_bootstrap_users()

injector = Injector([AppModule()])

app = Http(
    __name__,
    router=injector.get(Router),
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
)

# 上传大小硬上限（超出时 Flask 抛 413，由下面的 errorhandler 转成 JSON）；
# 更严格的运行时上限 max_upload_mb（默认 10MB）由上传接口按当前配置再校验一次
app.config["MAX_CONTENT_LENGTH"] = HARD_UPLOAD_LIMIT_BYTES


@app.errorhandler(413)
def _payload_too_large(_e):
    limit_mb = HARD_UPLOAD_LIMIT_BYTES // (1024 * 1024)
    return jsonify({"error": f"上传文件过大，最大 {limit_mb}MB"}), 413


# 全局鉴权中间件：除白名单外，所有接口都要带 JWT
app.before_request(authenticate)

# 审计日志定期清理：启动时先清一次，之后按间隔在后台守护线程里执行
_audit_cleanup_scheduler = AuditCleanupScheduler(
    interval_seconds=int(os.getenv("AUDIT_CLEANUP_INTERVAL_SECONDS", str(6 * 3600)))
)
_audit_cleanup_scheduler.start()

if __name__ == "__main__":
    # debug 默认关闭，仅本地调试时用 FLASK_DEBUG=1 开启
    app.run(
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "5000")),
        debug=os.getenv("FLASK_DEBUG", "0") == "1",
        use_reloader=False,  # 关掉 reloader，避免 Windows 下 Ctrl+C 卡进程（双进程问题）
    )
