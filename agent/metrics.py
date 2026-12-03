"""运行期计数：把"同时在处理多少请求"暴露出去，压测和线上排障都靠它。

只做加法，没有锁竞争问题：`itertools.count` / 简单整数在 CPython 里自增是原子的，
峰值用比较赋值（偶尔少记一次无所谓，指标不该拖慢请求）。
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_state = {
    "asgi_inflight": 0,
    "asgi_peak": 0,
    "streams_inflight": 0,
    "streams_peak": 0,
    "asks_inflight": 0,
    "asks_peak": 0,
    "thread_limited": 0,   # 撞到线程上限、排队等待的次数
    "stream_rejected": 0,  # 流式并发满了被拒的次数
}


def _bump(key: str, peak_key: str, delta: int) -> int:
    with _lock:
        value = max(0, _state[key] + delta)
        _state[key] = value
        if value > _state[peak_key]:
            _state[peak_key] = value
        return value


def enter(kind: str) -> int:
    """kind: asgi / streams / asks。返回进入后的并发数。"""
    key = f"{kind}_inflight"
    return _bump(key, f"{kind}_peak", 1)


def leave(kind: str) -> None:
    _bump(f"{kind}_inflight", f"{kind}_peak", -1)


def count(name: str) -> None:
    with _lock:
        _state[name] = _state.get(name, 0) + 1


def snapshot() -> dict:
    with _lock:
        return dict(_state)


def reset() -> None:
    with _lock:
        for key in list(_state):
            _state[key] = 0
