from pathlib import Path

from flask import render_template, send_from_directory

# React 前端构建产物目录（由 chatbot-ui/dist 同步而来）
WEB_DIR = Path(__file__).resolve().parents[2] / "web"


class AppHandler:
    """应用控制器"""

    def ping(self):
        return {"ping": "pong"}

    def index(self):
        """聊天界面首页：优先返回 React 构建产物，没有时回退到自带模板页"""
        if (WEB_DIR / "index.html").exists():
            return send_from_directory(str(WEB_DIR), "index.html")
        return render_template("index.html")

    def asset(self, filename):
        """React 构建产物里的 /assets/* 静态资源"""
        return send_from_directory(str(WEB_DIR / "assets"), filename)

    def favicon(self):
        """/favicon.svg"""
        return send_from_directory(str(WEB_DIR), "favicon.svg")
