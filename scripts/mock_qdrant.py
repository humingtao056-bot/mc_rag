"""假的 Qdrant 服务（内存版），用来在没有 Docker 时验证客户端/导入/检索代码。

实现的是 ``store/qdrant.py`` 用到的那些接口子集：

- ``PUT/DELETE/GET /collections/{name}``
- ``PUT /collections/{name}/index``
- ``PUT /collections/{name}/points``
- ``POST /collections/{name}/points/count``
- ``POST /collections/{name}/points/search``（余弦相似度 + keyword 过滤）

用法::

    python scripts/mock_qdrant.py --port 6333
    python scripts/import_qdrant.py --url http://127.0.0.1:6333 --collection demo
    python scripts/eval_retrieval.py --backend qdrant --url http://127.0.0.1:6333 --collection demo

内存占用随数据线性增长，只适合几百到几万条的小规模验证。
"""

from __future__ import annotations

import argparse
import json
import math
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

COLLECTIONS: dict[str, dict] = {}


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def match_filter(payload: dict, query_filter: dict | None) -> bool:
    if not query_filter:
        return True
    for clause in query_filter.get("must", []):
        key = clause.get("key")
        expected = (clause.get("match") or {}).get("value")
        if payload.get(key) != expected:
            return False
    return True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:  # noqa: N802
        parts = [p for p in urlparse(self.path).path.split("/") if p]
        if parts[:1] == ["collections"] and len(parts) == 2:
            coll = COLLECTIONS.get(parts[1])
            if coll is None:
                self._send(404, {"status": {"error": "Not found"}})
                return
            self._send(
                200,
                {
                    "result": {
                        "status": "green",
                        "points_count": len(coll["points"]),
                        "config": {"params": {"vectors": {"size": coll["dim"], "distance": "Cosine"}}},
                    }
                },
            )
            return
        if self.path.rstrip("/") in ("/health", "/"):
            self._send(200, {"title": "mock qdrant", "status": "ok"})
            return
        self._send(404, {"status": {"error": "Not found"}})

    def do_PUT(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        body = self._body()
        if len(parts) == 2 and parts[0] == "collections":
            dim = int(((body.get("vectors") or {}).get("size")) or 0)
            COLLECTIONS[parts[1]] = {"dim": dim, "points": {}}
            self._send(200, {"result": True})
            return
        if len(parts) == 3 and parts[0] == "collections" and parts[2] == "points":
            coll = COLLECTIONS.get(parts[1])
            if coll is None:
                self._send(404, {"status": {"error": "Not found"}})
                return
            for point in body.get("points", []):
                coll["points"][point["id"]] = {
                    "vector": point["vector"],
                    "payload": point.get("payload") or {},
                }
            self._send(200, {"result": {"status": "completed"}})
            return
        if len(parts) == 3 and parts[0] == "collections" and parts[2] == "index":
            self._send(200, {"result": {"status": "completed"}})
            return
        self._send(404, {"status": {"error": "Not found"}})

    def do_DELETE(self) -> None:  # noqa: N802
        parts = [p for p in urlparse(self.path).path.split("/") if p]
        if len(parts) == 2 and parts[0] == "collections":
            COLLECTIONS.pop(parts[1], None)
            self._send(200, {"result": True})
            return
        self._send(404, {"status": {"error": "Not found"}})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        body = self._body()
        if len(parts) == 4 and parts[0] == "collections" and parts[2] == "points":
            coll = COLLECTIONS.get(parts[1])
            if coll is None:
                self._send(404, {"status": {"error": "Not found"}})
                return
            if parts[3] == "count":
                self._send(200, {"result": {"count": len(coll["points"])}})
                return
            if parts[3] == "search":
                query = body.get("vector") or []
                limit = int(body.get("limit") or 10)
                query_filter = body.get("filter")
                scored = []
                for point_id, point in coll["points"].items():
                    if not match_filter(point["payload"], query_filter):
                        continue
                    scored.append((cosine(query, point["vector"]), point_id, point))
                scored.sort(key=lambda item: item[0], reverse=True)
                hits = [
                    {
                        "id": point_id,
                        "score": score,
                        "payload": point["payload"] if body.get("with_payload", True) else None,
                    }
                    for score, point_id, point in scored[:limit]
                ]
                self._send(200, {"result": hits})
                return
        if len(parts) == 3 and parts[0] == "collections" and parts[2] == "snapshots":
            self._send(200, {"result": {"name": "mock-snapshot"}})
            return
        self._send(404, {"status": {"error": "Not found"}})


def main() -> int:
    parser = argparse.ArgumentParser(description="假 Qdrant（内存版）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=6333)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"mock qdrant 已启动：http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
