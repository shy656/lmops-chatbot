"""项目入口：复用 app/http/app.py 中构建好的 Flask 应用。"""

import os

from app.http.app import app

if __name__ == "__main__":
    # debug 默认关闭（调试器可被利用执行任意代码）；本地调试时设 FLASK_DEBUG=1 开启
    app.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=os.getenv("FLASK_DEBUG", "0") == "1",
        use_reloader=False,  # 关掉 reloader，避免 Windows 下 Ctrl+C 卡进程（双进程问题）
    )
