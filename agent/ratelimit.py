"""给"会花钱"的接口装一道闸。

为什么需要：每个问答/排障/创作请求背后至少一次 LLM 调用，公网暴露时一条循环脚本就能把额度烧光。
这里用三层滑动窗口，任何一层超了就拒（429 + Retry-After）：

| 作用域 | 默认 | 防的是 |
| --- | --- | --- |
| global | 180 次/分钟 | 整体被打爆（也保护下游模型服务） |
| user | 40 次/分钟 | 单个登录账号刷接口 |
| ip | 12 次/分钟 | 匿名（未登录）刷接口、同一出口 IP 的并发脚本 |

实现刻意简单：单调时钟 + 每 key 一个 deque，不引依赖、不做分布式（单进程服务，够用）。
阈值用环境变量调：`MC_RAG_RL_GLOBAL` / `MC_RAG_RL_USER` / `MC_RAG_RL_IP` / `MC_RAG_RL_WINDOW`
（秒，默认 60）；任一设为 0 表示关闭该层。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


@dataclass
class Decision:
    ok: bool
    scope: str = ""          # global / user / ip
    retry_after: float = 0.0
    limit: int = 0
    used: int = 0
    window: float = 0.0

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "scope": self.scope,
            "retry_after": round(self.retry_after, 1),
            "limit": self.limit,
            "used": self.used,
            "window": self.window,
        }


@dataclass
class Scope:
    """一层窗口：limit 次 / window 秒，按 key 分桶。"""

    limit: int
    window: float = 60.0
    buckets: dict[str, deque] = field(default_factory=dict)

    def _prune(self, key: str, now: float) -> deque:
        bucket = self.buckets.get(key)
        if bucket is None:
            bucket = deque()
            self.buckets[key] = bucket
        while bucket and now - bucket[0] >= self.window:
            bucket.popleft()
        return bucket

    def hit(self, key: str) -> tuple[bool, float, int]:
        if self.limit <= 0:
            return True, 0.0, 0
        now = time.monotonic()
        bucket = self._prune(key, now)
        if len(bucket) >= self.limit:
            # 最早那次请求滑出窗口时才能再来一次
            return False, max(0.0, self.window - (now - bucket[0])), len(bucket)
        bucket.append(now)
        return True, 0.0, len(bucket)

    def used(self, key: str) -> int:
        return len(self._prune(key, time.monotonic()))

    def sweep(self) -> None:
        """清掉空桶，避免 key 爆炸（每 IP 一个 deque）。"""
        now = time.monotonic()
        for key in [k for k, b in self.buckets.items() if not b or now - b[-1] >= self.window]:
            self.buckets.pop(key, None)


class RedisScope:
    """多层部署时用 Redis 记数（固定窗口），接口和 Scope 一样。

    为什么固定窗口而不是滑动窗口：Redis 里做"精确滑动"要么用 ZSET（每次请求
    写一条、内存按请求数涨），要么用 Lua 脚本；对外部署时 60 秒粒度够用，
    固定窗口只写一个 INCR，崩溃重启也不丢计数。

    Redis 挂了不拦人：记一条 warning，本进程内降级成内存滑动窗口。
    """

    def __init__(self, limit: int, window: float = 60.0, client=None, name: str = "") -> None:
        self.limit = limit
        self.window = window
        self.name = name
        self._client = client
        self._fallback = Scope(limit, window)
        self._warned = False
        self._lock = threading.Lock()

    # -- 内部 -------------------------------------------------------------
    @staticmethod
    def _slot(window: float) -> int:
        return int(time.time() // window)

    def _key(self, key: str, slot: int) -> str:
        return f"mcrag:rl:{self.name}:{key}:{slot}"

    def _redis_hit(self, key: str) -> tuple[bool, float, int]:
        slot = self._slot(self.window)
        name = self._key(key, slot)
        used = int(self._client.incr(name) or 0)
        if used == 1:
            self._client.expire(name, int(self.window) + 5)
        retry = self.window - (time.time() - slot * self.window)
        if used > self.limit:
            return False, max(0.0, retry), used
        return True, 0.0, used

    # -- 对外 -------------------------------------------------------------
    def hit(self, key: str) -> tuple[bool, float, int]:
        if self.limit <= 0:
            return True, 0.0, 0
        if self._client is not None:
            try:
                return self._redis_hit(key)
            except Exception as exc:  # noqa: BLE001 - 降级比 500 好
                with self._lock:
                    if not self._warned:
                        self._warned = True
                        logging.getLogger("MC_RAG").warning("Redis 限流不可用，降级为进程内计数：%s", exc)
        return self._fallback.hit(key)

    def used(self, key: str) -> int:
        if self.limit <= 0:
            return 0
        if self._client is not None:
            try:
                value = self._client.get(self._key(key, self._slot(self.window)))
                return int(value or 0)
            except Exception:  # noqa: BLE001
                pass
        return self._fallback.used(key)

    def sweep(self) -> None:
        """固定窗口靠 TTL 自己过期，这里只需要清理降级桶。"""
        self._fallback.sweep()


class Limiter:
    def __init__(
        self,
        *,
        global_limit: int = 180,
        user_limit: int = 40,
        ip_limit: int = 12,
        window: float = 60.0,
        redis_client=None,
    ):
        self.window = window
        if redis_client is not None:
            self.global_scope = RedisScope(global_limit, window, redis_client, "global")
            self.user_scope = RedisScope(user_limit, window, redis_client, "user")
            self.ip_scope = RedisScope(ip_limit, window, redis_client, "ip")
            self.backend = "redis"
        else:
            self.global_scope = Scope(global_limit, window)
            self.user_scope = Scope(user_limit, window)
            self.ip_scope = Scope(ip_limit, window)
            self.backend = "memory"
        self._lock = threading.Lock()
        self._calls = 0

    @classmethod
    def from_env(cls) -> "Limiter":
        window = _env_int("MC_RAG_RL_WINDOW", 60) or 60
        client = _redis_client_from_env()
        return cls(
            global_limit=_env_int("MC_RAG_RL_GLOBAL", 180),
            user_limit=_env_int("MC_RAG_RL_USER", 40),
            ip_limit=_env_int("MC_RAG_RL_IP", 12),
            window=float(window),
            redis_client=client,
        )

    def check(self, *, ip: str = "", user: str = "") -> Decision:
        """三层依次判定。**任何一层通过就记账**，所以被拒的请求不会消耗其它层的额度。"""
        with self._lock:
            ok, retry, used = self.global_scope.hit("all")
            if not ok:
                return Decision(False, "global", retry, self.global_scope.limit, used, self.window)
            if user:
                ok, retry, used = self.user_scope.hit(user)
                if not ok:
                    return Decision(False, "user", retry, self.user_scope.limit, used, self.window)
            if ip:
                ok, retry, used = self.ip_scope.hit(ip)
                if not ok:
                    return Decision(False, "ip", retry, self.ip_scope.limit, used, self.window)
            self._calls += 1
            if self._calls % 500 == 0:
                for scope in (self.global_scope, self.user_scope, self.ip_scope):
                    scope.sweep()
        return Decision(True, "", 0.0, self.ip_scope.limit if ip else self.global_scope.limit, 0, self.window)

    def snapshot(self, *, ip: str = "", user: str = "") -> dict:
        return {
            "backend": self.backend,
            "global": {"limit": self.global_scope.limit, "used": self.global_scope.used("all")},
            "user": {"limit": self.user_scope.limit, "used": self.user_scope.used(user) if user else 0},
            "ip": {"limit": self.ip_scope.limit, "used": self.ip_scope.used(ip) if ip else 0},
            "window": self.window,
        }


def _redis_client_from_env():
    """`MC_RAG_RL_BACKEND=redis` 时才连；连不上返回 None（自动退回内存）。"""
    backend = (os.environ.get("MC_RAG_RL_BACKEND") or "memory").strip().lower()
    if backend != "redis":
        return None
    try:
        from store.redis import RedisClient

        client = RedisClient(
            host=os.environ.get("MC_RAG_REDIS_HOST", "127.0.0.1"),
            port=int(os.environ.get("MC_RAG_REDIS_PORT", "6379")),
            password=os.environ.get("MC_RAG_REDIS_PASSWORD", ""),
            db=int(os.environ.get("MC_RAG_REDIS_DB", "0")),
        )
        client.connect()
        if not client.ping():
            raise RuntimeError("PING 没回 PONG")
        logging.getLogger("MC_RAG").info("限流后端：Redis（多进程共享计数）")
        return client
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("MC_RAG").warning("限流后端 Redis 不可用，退回进程内计数：%s", exc)
        return None


_LIMITER: Limiter | None = None
_LOCK = threading.Lock()


def limiter() -> Limiter:
    """进程内单例（首次调用时按环境变量建）。"""
    global _LIMITER
    if _LIMITER is None:
        with _LOCK:
            if _LIMITER is None:
                _LIMITER = Limiter.from_env()
    return _LIMITER


def reset(limiter_obj: Limiter | None = None) -> None:
    """测试用：换掉单例。"""
    global _LIMITER
    with _LOCK:
        _LIMITER = limiter_obj
