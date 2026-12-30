"""项目入口：复用 app/http/app.py 中构建好的 Flask 应用。

- 生产（默认）：waitress 多线程 WSGI 服务器（Flask 自带的开发服务器只适合本地调试）
- 本地调试：设 FLASK_DEBUG=1 走 Flask 开发服务器并开启调试器

环境变量：
- HOST / PORT：监听地址与端口（默认 0.0.0.0:5000）
- WAITRESS_THREADS：waitress 工作线程数（默认 8，够覆盖并发对话 + 后台任务）
"""

import logging
import os

from app.http.app import app

logger = logging.getLogger(__name__)


def serve():
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "5000"))
    if os.getenv("FLASK_DEBUG", "0") == "1":
        # 本地调试：Flask 自带服务器 + 调试器（生产绝不开启）
        app.run(host=host, port=port, debug=True, use_reloader=False)
        return

    from waitress import serve as waitress_serve

    threads = max(1, int(os.getenv("WAITRESS_THREADS", "8")))
    logger.info("waitress 已启动：http://%s:%s（线程数 %s）", host, port, threads)
    waitress_serve(app, host=host, port=port, threads=threads, ident="llmops")


if __name__ == "__main__":
    serve()
