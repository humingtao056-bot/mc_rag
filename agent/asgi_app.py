"""ASGI 版服务：把现有的 BaseHTTPRequestHandler 逻辑挂到 uvicorn 上。

为什么用适配层而不是重写路由
----------------------------
`agent/server.py` 里已经有 30 多个接口（问答、SSE、排障、创作、会话、登录、
论坛、上传、审核、浮窗……），鉴权/限流/归属判断都在里面。重写一遍等于把
这些逻辑复制一份，两套代码必然漂移。

所以这里的做法是：把一个 ASGI 请求翻译成 "一次 Handler 调用"——
- 请求体 → `BytesIO`，请求头 → `email.message.Message`；
- Handler 的 `send_response/send_header/end_headers/wfile.write` 被接管：
  普通响应攒进 buffer，`/api/stream` 则把每段字节塞进线程安全队列；
- 同步的 handler 逻辑放进 **有界线程池**（`anyio.to_thread` + CapacityLimiter），
  队列里的字节由 async generator 逐段吐给客户端。

得到什么：uvicorn 的事件循环、keep-alive、优雅停机、有界并发（超出上限就排队
而不是无限开线程），路由与行为一行不改。

得不到什么：模型调用/检索仍然是同步阻塞的，所以真正的瓶颈还是线程数；
想彻底异步化，要把 `llm/`、`embed/`、`retrieve/` 全换成 httpx.AsyncClient。
"""

from __future__ import annotations

import asyncio
import contextlib
import email.message
import io
import json
import logging
import os
import queue
import time

import anyio
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from agent import async_llm, async_retrieval, memorywriter, metrics
from agent.server import AgentService, Handler


def _looks_like_knowledge(question: str) -> bool:
    """粗判一句"值不值得先异步检索一次"。

    命中 MC 术语就预取；纯闲聊/问候不预取（省 60–80 ms，也省一次 Milvus 查询）。
    判错不会影响正确性：预取到的 hits 会传进图里，图发现不需要就丢掉。
    """
    try:
        from llm.intent import has_mc_term

        if has_mc_term(question):
            return True
    except Exception:  # 词表加载失败就当是知识问题
        return True
    return len(question) >= 8


def _retrieval_options(top_k: int) -> async_retrieval.AsyncRetrievalOptions:
    options = async_retrieval.AsyncRetrievalOptions()
    if top_k:
        options.top = int(top_k)
    return options

logger = logging.getLogger("MC_RAG")

# 同时能跑多少个请求：超过就排队。SSE 会一直占着一个名额直到答完。
MAX_CONCURRENCY = int(os.environ.get("MC_RAG_ASGI_THREADS", "32"))
#: 同时在跑的流式连接上限。超了直接 503（SSE 里塞一条 error 事件），不做无限排队——
#: 流式连接是长连接，排队的用户体验比"马上知道忙"更差。
MAX_STREAMS = int(os.environ.get("MC_RAG_MAX_STREAMS", "32"))
# SSE 走原生异步（httpx 流式）；置 0 可退回"整段都在线程里"的老路径
ASYNC_STREAM = os.environ.get("MC_RAG_ASYNC_STREAM", "1") in ("1", "true", "yes")
_DONE = object()


def _headers_from_request(request: Request) -> email.message.Message:
    msg = email.message.Message()
    for key, value in request.headers.items():
        msg[key] = value
    return msg


class _Collector:
    """接管 Handler 的 HTTP 写操作。"""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.status = 200
        self.headers: list[tuple[str, str]] = []
        self.body = bytearray()
        # 流式模式：handler 在阻塞线程里写，事件循环通过 asyncio.Queue 收。
        # （早先版本在这里挂了个线程去 queue.get，6 路并发时白多 6 个线程抢 GIL，
        #  实测整段延迟从 2.4 s 涨到 4.4 s。）
        self.loop = loop
        self.aqueue: asyncio.Queue | None = None if loop is None else asyncio.Queue()
        self.headers_ready = __import__("threading").Event()
        self.finished = __import__("threading").Event()

    # BaseHTTPRequestHandler 的接口
    def send_response(self, code: int, message: str | None = None) -> None:
        self.status = int(code)

    def send_header(self, key: str, value: str) -> None:
        self.headers.append((str(key), str(value)))

    def end_headers(self) -> None:
        self.headers_ready.set()

    def log_message(self, fmt: str, *args) -> None:  # noqa: D401 - 兼容
        logger.debug("asgi - " + (fmt % args))

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self.status = int(code)
        self.headers.append(("Content-Type", "text/plain; charset=utf-8"))
        self.body.extend((message or "").encode())

    # wfile
    def write(self, data) -> int:
        if self.aqueue is not None:
            self.loop.call_soon_threadsafe(self.aqueue.put_nowait, bytes(data))
        else:
            self.body.extend(bytes(data))
        return len(data)

    def flush(self) -> None:  # pragma: no cover - 兼容
        return None

    # 头部整理成 ASGI 的 headers 列表
    def asgi_headers(self) -> dict[str, str]:
        out: dict[str, str] = {}
        cookies: list[str] = []
        for key, value in self.headers:
            if key.lower() == "set-cookie":
                cookies.append(value)
            else:
                out[key] = value
        if len(cookies) == 1:
            out["set-cookie"] = cookies[0]
        elif cookies:
            out["set-cookie"] = "\n".join(cookies)  # Starlette 支持多值，这里退化成换行
        return out


class _DevNullServer:
    """Handler 偶尔会摸 server 属性，给个占位。"""

    server_address = ("127.0.0.1", 0)
    server_port = 0


class _ASGIHandler(Handler):
    """把 HTTP 写操作全部转给 collector。

    注意必须覆盖 `send_response/send_header/end_headers` 三个方法本身：
    `BaseHTTPRequestHandler` 会把状态行与响应头攒进 `_headers_buffer`，
    到 `end_headers()` 时一次性 flush 到 `self.wfile`——只接管 wfile 的话，
    这些字节会混进响应体（第一版就是这样，客户端收到了 "HTTP/1.0 200 OK…" 开头的 JSON）。
    """

    def send_response(self, code, message=None):  # noqa: D102
        self.wfile.send_response(code, message)

    def send_header(self, key, value):  # noqa: D102
        self.wfile.send_header(key, value)

    def end_headers(self):  # noqa: D102
        self.wfile.end_headers()

    def send_error(self, code, message=None, explain=None):  # noqa: D102
        self.wfile.send_error(code, message, explain)

    def log_request(self, code="-", size="-"):
        return None


def _make_handler(request: Request, body: bytes, collector: _Collector):
    """绕开 BaseHTTPRequestHandler.__init__（那会直接读 socket），手工装配实例。"""
    handler = object.__new__(_ASGIHandler)
    handler.command = request.method
    handler.path = request.url.path + (("?" + request.url.query) if request.url.query else "")
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"{request.method} {handler.path} HTTP/1.1"
    handler.headers = _headers_from_request(request)
    handler.rfile = io.BytesIO(body)
    handler.wfile = collector
    handler.client = request.client.host if request.client else ""
    handler.client_address = (handler.client, request.client.port if request.client else 0)
    handler.server = _DevNullServer()
    handler.close_connection = True
    return handler


async def _run_blocking(fn, *args, **kwargs):
    return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))


def _execute(request: Request, body: bytes, collector: _Collector) -> None:
    handler = _make_handler(request, body, collector)
    try:
        if request.method == "POST":
            _ASGIHandler.do_POST(handler)
        elif request.method == "HEAD":
            _ASGIHandler.do_GET(handler)
        else:
            _ASGIHandler.do_GET(handler)
    except Exception:  # pragma: no cover - 兜底
        logger.exception("ASGI 请求处理失败")
        if collector.aqueue is None:
            collector.status = 500
            collector.headers.append(("Content-Type", "application/json; charset=utf-8"))
            collector.body = bytearray(
                json.dumps({"error": "internal_error"}, ensure_ascii=False).encode()
            )
    finally:
        collector.headers_ready.set()
        collector.finished.set()
        if collector.aqueue is not None:
            collector.loop.call_soon_threadsafe(collector.aqueue.put_nowait, _DONE)


async def _stream_response(request: Request, body: bytes, collector: _Collector) -> Response:
    loop = asyncio.get_running_loop()
    # 请求在后台跑，我们先把响应头等到手（handler 会先 send headers 再吐正文）
    task = loop.run_in_executor(None, _execute, request, body, collector)
    await loop.run_in_executor(None, collector.headers_ready.wait)

    async def gen():
        while True:
            item = await collector.aqueue.get()
            if item is _DONE:
                break
            # 把已经攒下的一起发走：一次 SSE 有几百个小 chunk，
            # 逐段 yield 会把整段耗时放大（实测 6 路并发慢 20%+）。
            parts = [item]
            while not collector.aqueue.empty():
                nxt = collector.aqueue.get_nowait()
                if nxt is _DONE:
                    collector.aqueue.put_nowait(_DONE)  # 还回去，下一轮处理
                    break
                parts.append(nxt)
            yield b"".join(parts)
        await task

    headers = collector.asgi_headers()
    headers.pop("Content-Length", None)  # 长度未知，交给分块传输
    return StreamingResponse(
        gen(),
        status_code=collector.status,
        headers=headers,
        media_type=headers.get("Content-Type", "text/event-stream; charset=utf-8"),
    )


async def _entry(request: Request) -> Response:
    metrics.enter("asgi")
    try:
        return await _dispatch(request)
    finally:
        metrics.leave("asgi")


async def _dispatch(request: Request) -> Response:
    try:
        body = await request.body()
    except Exception:  # pragma: no cover - 客户端断开
        return Response(status_code=400)

    # SSE 走原生异步：检索仍在线程里跑（几秒），生成走 httpx.AsyncClient，
    # 一条流不再占一个线程直到答完。
    if request.url.path == "/api/stream" and ASYNC_STREAM:
        return await _async_stream(request, body)

    collector = _Collector(asyncio.get_running_loop() if request.url.path == "/api/stream" else None)
    limiter = _LIMITER
    if request.url.path == "/api/stream":
        # SSE 必须边算边发，不能等 handler 跑完
        try:
            await limiter.acquire()
        except RuntimeError:  # pragma: no cover
            return Response(json.dumps({"error": "busy"}), status_code=503, media_type="application/json")
        try:
            return await _stream_response(request, body, collector)
        finally:
            limiter.release()

    try:
        await limiter.acquire()
    except RuntimeError:  # pragma: no cover
        return Response(json.dumps({"error": "busy"}), status_code=503, media_type="application/json")
    try:
        await _run_blocking(_execute, request, body, collector)
    finally:
        limiter.release()

    headers = collector.asgi_headers()
    media_type = headers.pop("Content-Type", "application/json; charset=utf-8")
    return Response(bytes(collector.body), status_code=collector.status, headers=headers, media_type=media_type)


_LIMITER = anyio.CapacityLimiter(MAX_CONCURRENCY)
SERVICE = AgentService()
Handler.service = SERVICE


def _sse(event: dict) -> bytes:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")


async def _async_stream(request: Request, body: bytes) -> Response:
    """原生异步 SSE：检索丢线程池，生成用 httpx 的异步流。事件顺序与同步版一致。"""
    # 登录 + 限流闸门必须在这里也过一次：线程版的 /api/stream 走 Handler.do_POST 会过闸，
    # 但这条异步路径完全绕开了 do_POST——之前对外模式里匿名用户能直接流式问答，就是这个洞。
    gate_probe = _make_handler(request, b"", _Collector())
    if not await anyio.to_thread.run_sync(gate_probe._rate_guard):
        collector = gate_probe.wfile
        return Response(
            bytes(collector.body),
            status_code=collector.status or 401,
            headers=dict(collector.headers),
            media_type="application/json; charset=utf-8",
        )

    try:
        payload = json.loads(body or b"{}")
    except json.JSONDecodeError:
        return Response(_sse({"type": "error", "error": "请求体不是合法 JSON"}), status_code=400,
                        media_type="text/event-stream; charset=utf-8")
    question = str(payload.get("question") or "").strip()
    if not question:
        return Response(_sse({"type": "error", "error": "question 不能为空"}), status_code=400,
                        media_type="text/event-stream; charset=utf-8")
    session_id = str(payload.get("session_id") or "default")
    use_fqa = payload.get("use_fqa")
    top_k = int(payload.get("top_k") or 0)

    # 归属校验复用同步版那套（读 Cookie / Bearer）。_owner() 会把这次分配到/新发的匿名身份
    # 缓存在 handler 上，所以紧接着调 _session_owner 拿到的是同一个身份。
    probe = _make_handler(request, b"", _Collector())
    cookie = ""
    try:
        owner, cookie = await anyio.to_thread.run_sync(probe._owner)
        owner = await anyio.to_thread.run_sync(lambda: probe._session_owner(session_id))
    except Exception as exc:  # AuthError 在内部带 status
        status = getattr(exc, "status", 500)
        message = getattr(exc, "message", str(exc))
        return Response(_sse({"type": "error", "error": message, "code": getattr(exc, "code", "")}),
                        status_code=status, media_type="text/event-stream; charset=utf-8")

    # 准入判断与计数之间不能有 await（同一事件循环里就是原子的），否则几个并发请求会一起通过检查。
    admitted = metrics.enter("streams")
    if admitted > MAX_STREAMS:
        metrics.leave("streams")
        metrics.count("stream_rejected")
        return Response(_sse({"type": "error", "error": "并发流式连接已满，请稍后再试",
                              "code": "too_many_streams"}),
                        status_code=503, media_type="text/event-stream; charset=utf-8")

    async def gen():
        try:
            async for chunk in _stream_events(question, session_id, use_fqa, top_k, owner):
                yield chunk
        finally:
            metrics.leave("streams")

    headers = {
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
        "Connection": "close",
    }
    if cookie:
        # 流式响应也要把匿名身份写回浏览器，否则每条流都被当成新访客，记忆全散在各自的 owner 上。
        headers["Set-Cookie"] = cookie
    return StreamingResponse(gen(), media_type="text/event-stream; charset=utf-8", headers=headers)


async def _stream_events(question: str, session_id: str, use_fqa, top_k: int, owner: str):
    """把一次流式问答拆成事件序列（meta → delta* → done）。"""
    # 检索也走异步：embedding（8100）与 Milvus（19530）都是 httpx，不再占线程池。
    # FQA 直答与闲聊本来就不需要检索，多花这 60~80 ms 不值当——但那两个分支要等意图/
    # FQA 判定之后才知道，所以这里只在"看起来是 MC 知识问题"时预取。
    hits = None
    fqa_hit = None
    retrieve_ms = 0.0
    started = time.perf_counter()
    try:
        if _looks_like_knowledge(question):
            # FQA 与 RAG 都是 60~80 ms 的网络往返：并发发出，命中 FQA 时 RAG 那一路直接丢弃。
            retrieve_started = time.perf_counter()
            fqa_task = asyncio.ensure_future(async_retrieval.fqa_lookup(question))
            rag_task = asyncio.ensure_future(
                async_retrieval.retrieve(question, _retrieval_options(top_k)))
            fqa_hit, hits = await asyncio.gather(fqa_task, rag_task,
                                                 return_exceptions=False)
            retrieve_ms = (time.perf_counter() - retrieve_started) * 1000
    except Exception as exc:  # 预取失败就退回让图自己去查
        logger.warning("异步预取失败，回退同步检索：%s", exc)
        hits, fqa_hit = None, None

    try:
        result = await anyio.to_thread.run_sync(
            lambda: SERVICE.agent(use_fqa).run(question, session_id=session_id, top_k=top_k,
                                               hits=hits, retrieve_ms=retrieve_ms,
                                               fqa_hit=fqa_hit)
        )
    except Exception as exc:  # pragma: no cover - 检索失败
        logger.exception("异步流式检索失败")
        yield _sse({"type": "error", "error": str(exc)})
        return

    yield _sse({
        "type": "meta",
        "gate": result["gate"],
        "confidence": result.get("confidence", 0.0),
        "level": result.get("level", ""),
        "sources": result.get("sources") or [],
        "trace": result.get("trace", []),
    })

    collected: list[str] = []
    usage: dict = {}
    try:
        if result.get("answer") is not None:
            collected.append(result["answer"])
            yield _sse({"type": "delta", "text": result["answer"]})
        elif result.get("messages"):
            chat = async_llm.shared()
            async for event in chat.stream_text_with_usage(result["messages"]):
                if event["type"] == "delta":
                    collected.append(event["text"])
                    yield _sse(event)
                else:
                    usage = event.get("usage") or {}
    except Exception as exc:  # pragma: no cover - 生成失败
        logger.error("异步流式生成失败：%s", exc)
        yield _sse({"type": "error", "error": str(exc)})

    answer = "".join(collected)
    elapsed = round((time.perf_counter() - started) * 1000, 1)
    yield _sse({"type": "done", "elapsed_ms": elapsed, "usage": usage})

    def _bookkeeping():
        SERVICE.stats["questions"] += 1
        gate = result["gate"]
        if gate in SERVICE.stats:
            SERVICE.stats[gate] += 1
        SERVICE.stats["tokens"] += int(usage.get("total_tokens") or 0)
        if answer:
            SERVICE.memory.add_turn(session_id, question, answer, gate, owner=owner)
            SERVICE.maybe_compress(session_id)

    # 写库交给单线程队列：请求侧只做一次 put_nowait，不占工作线程也不用等落盘。
    memorywriter.writer().submit(_bookkeeping)


async def _asgi_stats(request: Request) -> Response:
    """给压测看的事件循环侧指标：线程池借出数、流式并发、准入拒绝数。

    "线程数"不好用（线程池会常驻），真正能说明问题的是**此刻借出了几个**。
    """
    limiter = anyio.to_thread.current_default_thread_limiter()
    stats = limiter.statistics()
    return Response(json.dumps({
        "threads": {"borrowed": stats.borrowed_tokens, "total": stats.total_tokens,
                    "waiting": stats.tasks_waiting, "capacity": MAX_CONCURRENCY},
        "metrics": metrics.snapshot(),
    }), media_type="application/json")


@contextlib.asynccontextmanager
async def _lifespan(app):
    """anyio 的默认线程池上限是 40，和 MC_RAG_ASGI_THREADS 不是一回事。

    必须在事件循环里改（默认 limiter 存在 RunVar 上），所以放在 lifespan 而不是模块导入时。
    """
    try:
        limiter = anyio.to_thread.current_default_thread_limiter()
        limiter.total_tokens = MAX_CONCURRENCY
        logger.info("anyio 默认线程上限调为 %s", MAX_CONCURRENCY)
    except Exception:  # pragma: no cover - 老版本 anyio
        logger.warning("无法调整 anyio 默认线程上限，沿用默认值")
    yield


routes = [Route("/api/asgi-stats", _asgi_stats, methods=["GET"]),
          Route("/{path:path}", _entry, methods=["GET", "POST", "HEAD"])]
app = Starlette(routes=routes, lifespan=_lifespan)
logger.info("MC_RAG ASGI 已装配（并发上限 %s）", MAX_CONCURRENCY)


def main() -> None:
    import uvicorn

    host = os.environ.get("MC_AGENT_HOST", "127.0.0.1")
    port = int(os.environ.get("MC_AGENT_PORT", "8091"))
    # 有证书就直接起 HTTPS（自签也行）；没有就让反代终止 TLS。
    cert = os.environ.get("MC_RAG_TLS_CERT", "")
    key = os.environ.get("MC_RAG_TLS_KEY", "")
    tls = {"ssl_certfile": cert, "ssl_keyfile": key} if cert and key else {}
    scheme = "https" if tls else "http"
    shown = "0.0.0.0" if host in ("0.0.0.0", "::") else host
    logger.info("ASGI 服务：%s://%s:%s （线程上限 %s / 流上限 %s）",
                scheme, shown, port, MAX_CONCURRENCY, MAX_STREAMS)
    uvicorn.run(app, host=host, port=port, log_level="info", timeout_keep_alive=30, **tls)


if __name__ == "__main__":
    main()
