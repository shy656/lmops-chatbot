"""进程内滑动窗口限流：用于注册、登录、对话频率限制。

设计取舍：
- 单进程内存实现，零依赖、无额外 IO；多 worker 部署时每个进程独立计数（阈值可乘 worker 数调整）。
- 每个 key 保存最近一次窗口内的命中时间戳；超过阈值时返回需要等待的秒数（Retry-After）。
- limit <= 0 表示不限制。
"""

import threading
import time
from collections import deque

from flask import request

from config.settings import Settings


class SlidingWindowLimiter:
    """线程安全的滑动窗口限流器（clock 可注入，方便测试）。"""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[deque, int]] = {}
        self._checks = 0

    def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """记录一次请求。返回 (是否允许, 超限时建议等待的秒数)。"""
        if limit <= 0:
            return True, 0
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            entry = self._entries.get(key)
            hits = entry[0] if entry else deque()
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                retry_after = max(1, int(hits[0] + window_seconds - now + 0.999))
                self._entries[key] = (hits, window_seconds)
                return False, retry_after
            hits.append(now)
            self._entries[key] = (hits, window_seconds)
            self._checks += 1
            if self._checks % 500 == 0:
                self._prune(now)
            return True, 0

    def _prune(self, now: float):
        stale = [
            key for key, (hits, window) in self._entries.items()
            if not hits or hits[-1] <= now - window
        ]
        for key in stale:
            self._entries.pop(key, None)

    def reset(self):
        """清空所有计数（测试用）。"""
        with self._lock:
            self._entries.clear()


limiter = SlidingWindowLimiter()


def client_ip(req=None) -> str:
    """取客户端 IP：默认用 remote_addr；只有显式信任代理时才看 X-Forwarded-For 首个地址。"""
    req = req or request
    if getattr(Settings(), "trust_proxy", False):
        forwarded = req.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip() or "unknown"
    return req.remote_addr or "unknown"
