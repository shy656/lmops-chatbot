from flask import render_template


class AppHandler:
    """应用控制器"""

    def ping(self):
        return {"ping": "pong"}

    def index(self):
        """聊天界面首页"""
        return render_template("index.html")
