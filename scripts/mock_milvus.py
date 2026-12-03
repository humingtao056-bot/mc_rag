"""内存版假 Milvus（REST /v2/vectordb），用于没有 Docker 时验证导入/检索链路。

    python scripts/mock_milvus.py --port 19530

只实现本项目用到的接口：collections/{has,create,load,describe,list,drop,flush}、
entities/{insert,query,search,delete}。向量用内积（IP）排序，filter 只认
``字段 == "值"`` 与 ``字段 in [...]`` 这两种简单表达式。
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

COLLECTIONS: dict[str, dict] = {}
LOCK = threading.Lock()

FILTER_EQ = re.compile(r"(\w+)\s*==\s*[\"']([^\"']*)[\"']")
FILTER_IN = re.compile(r"(\w+)\s+in\s+\[([^\]]*)\]")


def match_filter(row: dict, expr: str) -> bool:
    if not expr:
        return True
    for field, value in FILTER_EQ.findall(expr):
        if str(row.get(field, "")) != value:
            return False
    for field, values in FILTER_IN.findall(expr):
        allowed = {item.strip().strip("\"'") for item in values.split(",")}
        if str(row.get(field, "")) not in allowed:
            return False
    return True


def inner_product(a: list[float], b: list[float]) -> float:
    return float(sum(x * y for x, y in zip(a, b)))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # 静音
        return

    def _send(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            payload = {}
        path = self.path.split("?")[0]
        name = payload.get("collectionName", "")

        try:
            with LOCK:
                data = self._dispatch(path, name, payload)
        except KeyError as exc:
            self._send({"code": 100, "message": f"collection not found: {exc}"})
            return
        except Exception as exc:  # noqa: BLE001
            self._send({"code": 500, "message": str(exc)})
            return
        self._send({"code": 0, "data": data})

    def _dispatch(self, path: str, name: str, payload: dict):
        if path.endswith("/collections/has"):
            return {"has": name in COLLECTIONS}
        if path.endswith("/collections/list"):
            return {"collectionNames": list(COLLECTIONS)}
        if path.endswith("/collections/create"):
            fields = payload.get("schema", {}).get("fields", [])
            dim = 0
            for field in fields:
                if field.get("dataType") == "FloatVector":
                    dim = int(field.get("elementTypeParams", {}).get("dim", 0))
            COLLECTIONS[name] = {"dim": dim, "rows": {}, "metas": {}}
            return {}
        if path.endswith("/collections/drop"):
            COLLECTIONS.pop(name, None)
            return {}
        if path.endswith("/collections/load") or path.endswith("/collections/flush"):
            COLLECTIONS[name]
            return {}
        if path.endswith("/collections/describe"):
            cols = COLLECTIONS[name]
            return {"collectionName": name, "dimension": cols["dim"], "numEntities": len(cols["rows"])}
        if path.endswith("/entities/insert"):
            cols = COLLECTIONS[name]
            rows = payload.get("data") or []
            inserted = 0
            for row in rows:
                vector = row.get("dense_vector") or []
                key = row.get("id") or row.get("chunk_id")
                cols["rows"][key] = vector
                cols["metas"][key] = {k: v for k, v in row.items() if k != "dense_vector"}
                inserted += 1
            return {"insertCount": inserted}
        if path.endswith("/entities/delete"):
            cols = COLLECTIONS[name]
            expr = payload.get("filter") or payload.get("expr") or ""
            victims = [k for k, meta in cols["metas"].items() if match_filter(meta, expr)]
            for key in victims:
                cols["rows"].pop(key, None)
                cols["metas"].pop(key, None)
            return {"deleteCount": len(victims)}
        if path.endswith("/entities/query"):
            cols = COLLECTIONS[name]
            outputs = payload.get("outputFields") or []
            if outputs and outputs[0].startswith("count("):
                return [{"count(*)": len(cols["rows"])}]
            expr = payload.get("filter") or ""
            limit = int(payload.get("limit") or 10)
            rows = [
                cols["metas"][key]
                for key in cols["metas"]
                if match_filter(cols["metas"][key], expr)
            ][:limit]
            return rows
        if path.endswith("/entities/search"):
            cols = COLLECTIONS[name]
            query = (payload.get("data") or [[]])[0]
            limit = int(payload.get("limit") or 10)
            expr = payload.get("filter") or ""
            outputs = payload.get("outputFields") or []
            scored = []
            for key, vector in cols["rows"].items():
                meta = cols["metas"][key]
                if not match_filter(meta, expr):
                    continue
                scored.append((inner_product(query, vector), key))
            scored.sort(reverse=True)
            hits = []
            for score, key in scored[:limit]:
                meta = cols["metas"][key]
                hit = {"id": key, "distance": score}
                entity = {field: meta.get(field) for field in outputs if field in meta}
                hit["entity"] = entity
                hits.append(hit)
            return [hits]
        raise KeyError(path)


def main() -> int:
    parser = argparse.ArgumentParser(description="假 Milvus（REST）")
    parser.add_argument("--port", type=int, default=19530)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"mock milvus 监听 http://{args.host}:{args.port}（Ctrl+C 退出）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
