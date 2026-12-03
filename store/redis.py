"""极简 Redis 客户端（RESP2，纯 socket 实现，无 redis-py）。

用途：检索结果缓存、查询向量缓存、热词统计。小主机上的 Redis 只有 6379 一个
端口和密码，用不到连接池/集群，所以几十行手写协议就够。

    from store.redis import RedisClient
    r = RedisClient("127.0.0.1", 6379, password="123456", db=0)
    r.setex("k", 600, "v"); r.get("k")
"""

from __future__ import annotations

import hashlib
import socket


class RedisError(RuntimeError):
    pass


class RedisClient:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6379,
        password: str = "",
        db: int = 0,
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.password = password
        self.db = db
        self.timeout = timeout
        self._sock: socket.socket | None = None

    # ------------------------------------------------------------------ 连接
    def connect(self) -> None:
        if self._sock is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._sock = sock
        if self.password:
            self._command("AUTH", self.password)
        if self.db:
            self._command("SELECT", str(self.db))

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self) -> "RedisClient":
        self.connect()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # ------------------------------------------------------------------ RESP
    @staticmethod
    def _encode(args: tuple) -> bytes:
        parts = [b"*%d\r\n" % len(args)]
        for arg in args:
            data = arg if isinstance(arg, bytes) else str(arg).encode("utf-8")
            parts.append(b"$%d\r\n%s\r\n" % (len(data), data))
        return b"".join(parts)

    def _readline(self) -> bytes:
        assert self._sock is not None
        buffer = b""
        while not buffer.endswith(b"\r\n"):
            piece = self._sock.recv(1)
            if not piece:
                raise RedisError("连接被关闭")
            buffer += piece
        return buffer[:-2]

    def _read_reply(self):
        assert self._sock is not None
        line = self._readline()
        marker, rest = line[:1], line[1:]
        if marker == b"+":
            return rest.decode("utf-8", "replace")
        if marker == b"-":
            raise RedisError(rest.decode("utf-8", "replace"))
        if marker == b":":
            return int(rest)
        if marker == b"$":
            length = int(rest)
            if length == -1:
                return None
            data = b""
            while len(data) < length + 2:
                piece = self._sock.recv(length + 2 - len(data))
                if not piece:
                    raise RedisError("连接被关闭")
                data += piece
            return data[:length].decode("utf-8", "replace")
        if marker == b"*":
            count = int(rest)
            if count == -1:
                return None
            return [self._read_reply() for _ in range(count)]
        raise RedisError(f"无法解析的响应：{line[:40]!r}")

    def _command(self, *args):
        self.connect()
        assert self._sock is not None
        self._sock.sendall(self._encode(args))
        return self._read_reply()

    # ----------------------------------------------------------------- API
    def ping(self) -> bool:
        return self._command("PING") == "PONG"

    def get(self, key: str):
        return self._command("GET", key)

    def set(self, key: str, value, ex: int | None = None) -> bool:
        if ex:
            return self._command("SET", key, value, "EX", str(ex)) == "OK"
        return self._command("SET", key, value) == "OK"

    def setex(self, key: str, seconds: int, value) -> bool:
        return self._command("SETEX", key, str(seconds), value) == "OK"

    def delete(self, *keys: str) -> int:
        return int(self._command("DEL", *keys))

    def exists(self, key: str) -> bool:
        return bool(self._command("EXISTS", key))

    def incr(self, key: str) -> int:
        return int(self._command("INCR", key))

    def expire(self, key: str, seconds: int) -> bool:
        return bool(self._command("EXPIRE", key, str(seconds)))

    def ttl(self, key: str) -> int:
        return int(self._command("TTL", key))

    def hset(self, key: str, mapping: dict) -> int:
        args: list = ["HSET", key]
        for field, value in mapping.items():
            args.extend([field, value])
        return int(self._command(*args))

    def hgetall(self, key: str) -> dict:
        flat = self._command("HGETALL", key) or []
        return {flat[i]: flat[i + 1] for i in range(0, len(flat) - 1, 2)}

    def scan(self, match: str = "*", count: int = 500) -> list[str]:
        cursor, keys = "0", []
        while True:
            reply = self._command("SCAN", cursor, "MATCH", match, "COUNT", str(count))
            cursor, batch = reply[0], reply[1]
            keys.extend(batch)
            if cursor == "0":
                return keys

    def info(self, section: str = "") -> str:
        return self._command("INFO", section) if section else self._command("INFO")

    # -------------------------------------------------------------- 业务封装
    @staticmethod
    def cache_key(prefix: str, *parts) -> str:
        raw = "\x1f".join(str(part) for part in parts)
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]
        return f"mc_rag:{prefix}:{digest}"
