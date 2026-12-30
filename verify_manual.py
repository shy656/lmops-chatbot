"""手动验证脚本：检查服务端参数校验（非法请求应返回 400）与当前 max_tokens 配置。

用法（在 llmops 目录下）：
    env\\Scripts\\python.exe verify_manual.py

按提示输入用户名和密码（密码不回显）。也可以直接带参数：
    env\\Scripts\\python.exe verify_manual.py --username shy
"""

import argparse
import getpass
import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:5000"


def call(method: str, path: str, token: str | None = None, body=None):
    """发请求，返回 (状态码, 解析后的 JSON 或原始文本)。"""
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status = e.code
    try:
        return status, json.loads(raw)
    except Exception:
        return status, raw


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--username", "-u", default=None, help="登录用户名")
    parser.add_argument("--password", "-p", default=None, help="登录密码（不传则交互输入）")
    args = parser.parse_args()

    username = args.username or input("用户名: ").strip()
    password = args.password or getpass.getpass("密码（输入时不显示）: ")

    status, data = call("POST", "/auth/login", body={"username": username, "password": password})
    if status != 200 or not isinstance(data, dict) or "token" not in data:
        print(f"登录失败：HTTP {status}，{data}")
        return 1
    token = data["token"]
    print(f"登录成功：{username}（角色 {data.get('role')}）\n")

    passed = 0
    failed = 0

    def check(name, cond, detail):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  [PASS] {name}")
        else:
            failed += 1
            print(f"  [FAIL] {name} -> {detail}")

    print("一、非法参数应返回 400（修复前是 500）")
    cases = [
        ("message 为 null", {"message": None}),
        ("message 为数字", {"message": 123}),
        ("message 为空字符串", {"message": ""}),
        ("缺少 message 字段", {}),
        ("session_id 为字符串", {"message": "hi", "session_id": "abc"}),
        ("session_id 为布尔值", {"message": "hi", "session_id": True}),
        ("system 为数字", {"message": "hi", "system": 123}),
    ]
    for name, payload in cases:
        status, data = call("POST", "/chat", token, payload)
        check(name, status == 400, f"HTTP {status} {data}")

    print("\n二、合法请求应能正常返回")
    status, data = call("POST", "/chat", token, {"message": "你好，只回复两个字：收到"})
    ok = status == 200 and isinstance(data, dict) and "reply" in data
    check("正常发送一条消息返回 200 且含 reply", ok, f"HTTP {status} {str(data)[:120]}")
    if ok:
        print(f"       回复：{data['reply']!r}")

    print("\n三、当前 max_tokens 配置（用于验证截断效果）")
    status, data = call("GET", "/config", token)
    if status == 200 and isinstance(data, dict):
        print(f"  max_tokens = {data.get('max_tokens')}，temperature = {data.get('temperature')}")
        if data.get("max_tokens") == 60:
            print("  当前是 60：重启服务后，回复应明显变短（约 100 多字）。验证完请到设置页改回 4096。")
        else:
            print("  当前不是 60：想测截断可在设置页临时改成 60 并保存，再发一条长问题。")
    elif status == 403:
        print("  当前账号不是管理员，跳过 /config 查询（不影响上面两项验证）。")
    else:
        print(f"  /config 返回 HTTP {status}：{str(data)[:120]}")

    print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
