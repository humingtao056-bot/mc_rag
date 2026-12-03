"""单写线程的记忆落库队列。

为什么需要它：一次问答结束后要写 `turns`、更新 `sessions.updated_at`、偶尔触发摘要压缩。
这些是 sqlite 写入（毫秒级，但会在 GIL 下短暂阻塞）。放在请求线程里，40 路并发就是 40 个
线程同时抢一把写锁；放在事件循环里又会卡住其它协程。折中：**一个常驻写线程 + 队列**，
请求侧只做一次 `put_nowait`（微秒级），线程数从"每请求一个"降到常数 1。

顺带解决了另一个问题：sqlite 只有一个写者，排队反而比抢锁更快。

`flush()` 给测试和运维命令用：等队列排空再返回，保证"HTTP 返回了，库里就看得到"。
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Any, Callable

logger = logging.getLogger("mc_rag.memorywriter")


class MemoryWriter:
    def __init__(self, name: str = "memory-writer") -> None:
        self._queue: "queue.Queue[tuple[Callable[..., Any], tuple, dict] | None]" = queue.Queue()
        self._name = name
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._done.set()
        self.written = 0
        self.failed = 0

    # ---- 生命周期 ---------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread and thread.is_alive():
            self._queue.put(None)
            thread.join(timeout)

    # ---- 写入侧 -----------------------------------------------------------
    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        self.start()
        self._done.clear()
        self._queue.put((fn, args, kwargs))

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break
            fn, args, kwargs = item
            try:
                fn(*args, **kwargs)
                self.written += 1
            except Exception as exc:  # 记忆写失败不能影响用户看到的回答
                self.failed += 1
                logger.warning("记忆写入失败：%s", exc)
            finally:
                self._queue.task_done()
                if self._queue.unfinished_tasks == 0:
                    self._done.set()

    # ---- 读一致性 ---------------------------------------------------------
    def flush(self, timeout: float = 5.0) -> bool:
        """等队列排空。返回 False 表示超时（还有没写完的）。"""
        if self._queue.unfinished_tasks == 0:
            return True
        self.start()
        return self._done.wait(timeout)

    def pending(self) -> int:
        return self._queue.unfinished_tasks

    def stats(self) -> dict:
        return {"pending": self.pending(), "written": self.written, "failed": self.failed}


_writer: MemoryWriter | None = None
_writer_lock = threading.Lock()


def writer() -> MemoryWriter:
    global _writer
    with _writer_lock:
        if _writer is None:
            _writer = MemoryWriter()
        return _writer
