"""Agent 的 HTTP 服务：一次性回答 + SSE 流式 + 工具直调。

默认 8090，和一期 8080（纯 RAG）并存，方便 A/B 对比。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent import config, memorywriter, metrics, pending, tools
from agent.agents.qa import QAAgent
from agent.llm import chat_text, make_client, stream_text_with_usage
from agent.memory import Memory
from store.auth import AuthError

logger = logging.getLogger("MC_RAG")

MAX_BODY = 128 * 1024
MAX_QUESTION = 800

# 超过这么多轮就把老对话压成摘要（压一次要调模型，放后台线程）
COMPRESS_AFTER_TURNS = int(os.environ.get("MC_RAG_COMPRESS_AFTER", "12"))
# 未登录用户的会话归属：浏览器拿一个 UUID，就能有自己的一串对话
ANON_COOKIE = "mcrag_anon"
# 本机单用户部署可以设 MC_RAG_ANON_SHARED=1：所有匿名访客算同一个人，
# 这样换浏览器/清 Cookie 也还能看到自己的历史（多人对外时别开）。
ANON_SHARED = os.environ.get("MC_RAG_ANON_SHARED", "") in ("1", "true", "yes")
# 对外部署的三个开关：
#   MC_RAG_REQUIRE_LOGIN=1  → 调模型的接口必须登录（匿名只能看帖子、健康检查、日志判型）
#   MC_RAG_COOKIE_SECURE=1  → Cookie 带 Secure（只在 HTTPS 下开；HTTP 开了会收不到 Cookie）
#   MC_RAG_TRUST_PROXY=1    → 信反代的 X-Forwarded-For / X-Forwarded-Proto
REQUIRE_LOGIN = os.environ.get("MC_RAG_REQUIRE_LOGIN", "") in ("1", "true", "yes")
COOKIE_SECURE = os.environ.get("MC_RAG_COOKIE_SECURE", "") in ("1", "true", "yes")
TRUST_PROXY = os.environ.get("MC_RAG_TRUST_PROXY") == "1"


class AgentService:
    def __init__(self, **overrides) -> None:
        cfg = dict(config.__dict__)
        cfg.update({k: v for k, v in overrides.items() if v not in (None, "")})
        self.cfg = cfg
        self.memory = Memory(cfg["MEMORY_DB"])
        self._embed = None
        self._store = None
        self._intent = None
        self._fqa = None
        self._setup = None
        self._create = None
        self._loop = None
        self._auth = None
        self._orchestrator = None
        self._forum = None
        self._moderator = None
        self.started_at = time.time()
        self.stats = {
            "questions": 0,
            "errors": 0,
            "chitchat": 0,
            "smalltalk": 0,
            "fqa": 0,
            "low": 0,
            "setup": 0,
            "create": 0,
            "tools": 0,
            "posts": 0,
            "rejected_posts": 0,
            "tokens": 0,
        }

    # ---- 懒加载 -----------------------------------------------------------
    @property
    def embed(self):
        if self._embed is None:
            from embed.client import EmbeddingClient

            self._embed = EmbeddingClient(
                base_url=self.cfg["EMBED_BASE_URL"],
                api_key=self.cfg["EMBED_KEY"],
                model=self.cfg["EMBED_MODEL"],
                timeout=60,
                retries=2,
            )
        return self._embed

    @property
    def store(self):
        if self._store is None:
            from store.milvus import MilvusStore

            self._store = MilvusStore(uri=self.cfg["MILVUS_URI"], db_name=self.cfg["MILVUS_DB"], timeout=60, retries=2)
        return self._store

    @property
    def intent(self):
        if self._intent is None:
            from llm.intent import IntentClient

            self._intent = IntentClient(self.cfg["INTENT_URL"])
        return self._intent

    @property
    def fqa(self):
        if self._fqa is None:
            from retrieve.fqa import FqaIndex

            self._fqa = FqaIndex(self.store, self.cfg["FQA_COLLECTION"], threshold=self.cfg["FQA_THRESHOLD"])
        return self._fqa

    @property
    def setup_agent(self):
        if self._setup is None:
            from agent.agents.setup import SetupAgent

            self._setup = SetupAgent(embed_client=self.embed, milvus_store=self.store)
        return self._setup

    @property
    def create_agent(self):
        if self._create is None:
            from agent.agents.create import CreateAgent

            self._create = CreateAgent(chat_client=make_client())
        return self._create

    @property
    def auth(self):
        if self._auth is None:
            from store.auth import AuthStore

            self._auth = AuthStore()
        return self._auth

    @property
    def forum(self):
        if self._forum is None:
            from store.forum import ForumStore

            self._forum = ForumStore()
        return self._forum

    @property
    def moderator(self):
        if self._moderator is None:
            from agent.agents.moderate import ModerateAgent

            self._moderator = ModerateAgent(chat_client=make_client(temperature=0.0), vision=self._describe_image)
        return self._moderator

    @staticmethod
    def _describe_image(path: str) -> dict:
        from agent import vision

        return vision.describe(path)

    @property
    def tool_loop(self):
        if self._loop is None:
            from agent.agents.loop import ToolLoop

            self._loop = ToolLoop()
        return self._loop

    @property
    def orchestrator(self):
        if self._orchestrator is None:
            from agent.orchestrator import Orchestrator

            self._orchestrator = Orchestrator(
                self.agent(True), self.setup_agent, llm_client=make_client(), create_agent=self.create_agent
            )
        return self._orchestrator

    def agent(self, use_fqa: bool | None = None) -> QAAgent:
        return QAAgent(
            embed=self.embed,
            store=self.store,
            memory=self.memory,
            intent_client=self.intent,
            fqa_index=self.fqa,
            use_fqa=self.cfg["USE_FQA"] if use_fqa is None else use_fqa,
        )

    # ---- 健康 -------------------------------------------------------------
    def health(self) -> dict:
        import os
        import socket
        import urllib.request

        def probe_http(url: str) -> bool:
            try:
                with urllib.request.urlopen(url, timeout=1.5) as resp:
                    return 200 <= resp.status < 300
            except Exception:
                return False

        def probe_port(host: str, port: int) -> bool:
            try:
                with socket.create_connection((host, port), timeout=0.8):
                    return True
            except OSError:
                return False

        from urllib.parse import urlparse

        from agent import vision as vision_mod
        from store import db as dbmod

        milvus = urlparse(self.cfg["MILVUS_URI"])
        services = {
            "embed": probe_http(self.cfg["EMBED_BASE_URL"].rstrip("/") + "/models"),
            "intent": probe_http(self.cfg["INTENT_URL"].rstrip("/") + "/health"),
            "milvus": probe_port(milvus.hostname or "127.0.0.1", milvus.port or 19530),
            "fts": os.path.exists(self.cfg["FTS_DB"]),
            "llm_key": bool(os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("DASHSCOPE_API_KEY")),
            "mysql": dbmod.available(),
            "vision": vision_mod.available(),
        }
        return {
            "ok": all([services["embed"], services["intent"], services["milvus"], services["fts"]]),
            "uptime_s": round(time.time() - self.started_at, 1),
            # 当前进程线程数：并发压测时"一条 SSE 占不占线程"看这个最直观
            "threads": __import__("threading").active_count(),
            "services": services,
            "config": {
                "collection": self.cfg["COLLECTION"],
                "top_k": self.cfg["TOP_K"],
                "conf_high": self.cfg["CONF_HIGH"],
                "conf_mid": self.cfg["CONF_MID"],
                "fqa": self.cfg["USE_FQA"],
                "intent_threshold": self.cfg["INTENT_THRESHOLD"],
                "auth_backend": getattr(self._auth, "backend", "") if self._auth else "",
                "require_login": REQUIRE_LOGIN,
                "mysql": dbmod.dsn() if services["mysql"] else "",
            },
            "stats": self.stats,
            "pending": pending.stats(),
            "metrics": metrics.snapshot(),
            "memory_writer": memorywriter.writer().stats(),
        }

    # ---- 一次问答（非流式） -----------------------------------------------
    def answer(self, question: str, session_id: str = "default", use_fqa: bool | None = None, top_k: int = 0,
               owner: str = "") -> dict:
        started = time.perf_counter()
        result = self.agent(use_fqa).run(question, session_id=session_id, top_k=top_k)
        usage = {"total_tokens": 0}
        answer = result.get("answer")
        if answer is None and result.get("messages"):
            messages = result["messages"]
            # 闲聊不需要引用；RAG 才带资料
            chat = make_client()
            out = chat_text(messages, client=chat)
            answer = out.get("text", "")
            usage = out.get("usage") or {}
        else:
            messages = None

        payload = {
            "question": question,
            "answer": answer,
            "gate": result["gate"],
            "confidence": result.get("confidence", 0.0),
            "level": result.get("level", ""),
            "intent": result.get("intent"),
            "sources": result.get("sources") or [],
            "usage": usage,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "trace": result.get("trace", []),
            "session_id": session_id,
        }
        self.stats["questions"] += 1
        gate = payload["gate"]
        if gate in self.stats:
            self.stats[gate] += 1
        self.stats["tokens"] += int(usage.get("total_tokens") or 0)
        if answer:
            self.memory.add_turn(session_id, question, answer, gate, owner=owner)
            self.maybe_compress(session_id)
        return payload

    # ---- 记忆压缩 ---------------------------------------------------------
    def maybe_compress(self, session_id: str) -> None:
        """超过阈值把老对话压成摘要。放后台线程：压缩要调一次模型，不能拖慢回答。"""
        try:
            if self.memory.turn_count(session_id) <= COMPRESS_AFTER_TURNS:
                return
        except Exception:
            return

        def _work() -> None:
            try:
                self.memory.compress(session_id, lambda msgs: chat_text(msgs, client=make_client()).get("text", ""))
                logger.info("会话 %s 已压缩为摘要", session_id[:8])
            except Exception as exc:  # 压缩失败不影响对话
                logger.debug("压缩失败 %s: %s", session_id[:8], exc)

        threading.Thread(target=_work, daemon=True, name="memory-compress").start()

    # ---- 编排（多 Agent） -------------------------------------------------
    def orchestrate(self, text: str, session_id: str = "default", top_k: int = 0, owner: str = "") -> dict:
        started = time.perf_counter()
        result = self.orchestrator.run(text, session_id=session_id, top_k=top_k)
        payload = {
            "question": text,
            "answer": result.get("answer") or "",
            "gate": result.get("gate", "pipeline"),
            "confidence": result.get("confidence", 0.0),
            "level": result.get("level", ""),
            "sources": result.get("sources") or [],
            "orchestrator": result.get("orchestrator") or {},
            "pipeline_steps": result.get("pipeline_steps") or [],
            "crash": result.get("crash"),
            "kind": result.get("kind"),
            "artifact": result.get("artifact"),
            "problems": result.get("problems") or [],
            "diagnosis": result.get("diagnosis"),
            "followup": result.get("followup"),
            "note": result.get("note"),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "trace": result.get("trace") or [],
            "session_id": session_id,
        }
        self.stats["questions"] += 1
        route = (payload["orchestrator"] or {}).get("agent") or payload["gate"]
        key = route if route in self.stats else payload["gate"]
        if key in self.stats:
            self.stats[key] += 1
        if payload["answer"]:
            self.memory.add_turn(session_id, text[:200], payload["answer"], payload["gate"], owner=owner)
        self.maybe_compress(session_id)
        return payload

    # ---- 崩溃排障 ---------------------------------------------------------
    def diagnose(self, report: str, session_id: str = "default", owner: str = "") -> dict:
        started = time.perf_counter()
        result = self.setup_agent.diagnose(report, session_id=session_id)
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        result["session_id"] = session_id
        self.stats["questions"] += 1
        self.stats["setup"] += 1
        if result.get("answer"):
            question = f"[崩溃日志] {result['crash'].get('exception') or '未知异常'}"
            self.memory.add_turn(session_id, question, result["answer"], "setup", owner=owner)
        return result

    # ---- 工具自主调用 -----------------------------------------------------
    def loop(self, text: str, session_id: str = "default", max_steps: int = 4, owner: str = "") -> dict:
        started = time.perf_counter()
        history = self.memory.to_messages(session_id, limit=config.HISTORY_LIMIT)
        result = self.tool_loop.run(text, history=history[1:] if history else [], max_steps=max_steps)
        payload = {
            "question": text,
            "answer": result.get("answer") or "",
            "gate": "tools",
            "steps": result.get("steps") or [],
            "sources": result.get("sources") or [],
            "usage": result.get("usage") or {},
            "hit_limit": result.get("hit_limit", False),
            "tool_calls": result.get("tool_calls", 0),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "session_id": session_id,
        }
        self.stats["questions"] += 1
        self.stats["tools"] = self.stats.get("tools", 0) + 1
        self.stats["tokens"] = self.stats.get("tokens", 0) + int((payload["usage"] or {}).get("total_tokens") or 0)
        if payload["answer"]:
            self.memory.add_turn(session_id, text[:200], payload["answer"], "tools", owner=owner)
        return payload

    # ---- 创作 -------------------------------------------------------------
    def create(self, text: str, session_id: str = "default", owner: str = "") -> dict:
        started = time.perf_counter()
        result = self.create_agent.run(text, session_id=session_id)
        artifact = result.get("artifact") or {}
        if artifact:
            artifact = dict(artifact)
            artifact["url"] = f"/api/artifact/{artifact['filename']}"
        payload = {
            "question": text,
            "answer": result.get("answer") or "",
            "kind": result.get("kind", ""),
            "artifact": artifact,
            "problems": result.get("problems") or [],
            "plan": result.get("plan"),
            "repaired": result.get("repaired", False),
            "retrieved": result.get("retrieved", 0),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "trace": result.get("trace") or [],
            "session_id": session_id,
        }
        self.stats["questions"] += 1
        self.stats["create"] += 1
        if payload["answer"]:
            self.memory.add_turn(session_id, text[:200], payload["answer"], "create", owner=owner)
        return payload

    # ---- 论坛：发帖 / 审核 ------------------------------------------------
    def upload_media(self, user: dict, filename: str, data: bytes, mime: str = "") -> dict:
        from agent import media as mediakit

        info = mediakit.save(filename, data, owner_id=int(user["id"]), mime=mime)
        return self.forum.add_media(
            owner_id=int(user["id"]),
            kind=info["kind"],
            filename=info["filename"],
            mime=info["mime"],
            data=data,
            path=info["path"],
            sha256=info["sha256"],
            width=info["width"],
            height=info["height"],
            extract_text=info["extract_text"],
        )

    def submit_post(
        self,
        user: dict,
        title: str,
        body: str,
        category: str = "general",
        media_ids: list[int] | None = None,
    ) -> dict:
        media_ids = [int(x) for x in (media_ids or [])]
        post = self.forum.create_post(
            author_id=int(user["id"]),
            title=title,
            body=body,
            category=category,
            media_ids=media_ids,
            status="reviewing",
        )
        media = self.forum.media_for_post(int(post["id"]))
        verdict = self.moderator.review(post, media)
        status = "rejected" if verdict["decision"] == "reject" else "pending_admin"
        post = self.forum.set_review(int(post["id"]), verdict, status, verdict.get("reason") or "")
        self.stats["posts"] += 1
        if status == "rejected":
            self.stats["rejected_posts"] += 1
        logger.info("发帖：post=%s status=%s reason=%s", post["id"], status, verdict.get("reason"))
        return {"post": post, "review": verdict}

    def list_posts(
        self,
        status: str = "published",
        limit: int = 20,
        offset: int = 0,
        category: str = "",
        viewer: dict | None = None,
        mine: bool = False,
    ) -> dict:
        is_mod = bool(viewer and viewer.get("role") == "moderator")
        if status == "all" and is_mod:
            statuses: str | list[str] = ["reviewing", "pending_admin", "published", "rejected"]
        elif mine and viewer:
            statuses = ["reviewing", "pending_admin", "rejected", "published"]
        else:
            statuses = [status if status in ("published", "pending_admin") else "published"]
        posts = self.forum.list_posts(
            status=statuses,
            limit=limit,
            offset=offset,
            author_id=int(viewer["id"]) if (mine and viewer) else None,
            category=category or None,
            viewer_id=int(viewer["id"]) if viewer else None,
        )
        return {"posts": posts, "counts": self.forum.count_posts(), "limit": limit, "offset": offset}

    def moderate_post(self, admin: dict, post_id: int, action: str, reason: str = "") -> dict:
        return self.forum.moderate(post_id, int(admin["id"]), action, reason)

    # ---- 流式 -------------------------------------------------------------
    def stream(self, question: str, session_id: str = "default", use_fqa: bool | None = None, top_k: int = 0,
               owner: str = ""):
        started = time.perf_counter()
        result = self.agent(use_fqa).run(question, session_id=session_id, top_k=top_k)
        head = {
            "gate": result["gate"],
            "confidence": result.get("confidence", 0.0),
            "level": result.get("level", ""),
            "sources": result.get("sources") or [],
            "trace": result.get("trace", []),
        }
        yield {"type": "meta", **head}

        collected: list[str] = []
        usage: dict = {}
        if result.get("answer") is not None:
            text = result["answer"]
            collected.append(text)
            yield {"type": "delta", "text": text}
        elif result.get("messages"):
            for event in stream_text_with_usage(result["messages"], client=make_client()):
                if event["type"] == "delta":
                    collected.append(event["text"])
                    yield event
                else:
                    usage = event.get("usage") or {}
        answer = "".join(collected)
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        yield {"type": "done", "elapsed_ms": elapsed, "usage": usage}
        self.stats["questions"] += 1
        gate = result["gate"]
        if gate in self.stats:
            self.stats[gate] += 1
        self.stats["tokens"] += int(usage.get("total_tokens") or 0)
        if answer:
            self.memory.add_turn(session_id, question, answer, gate, owner=owner)
            self.maybe_compress(session_id)


class Handler(BaseHTTPRequestHandler):
    server_version = "MC_RAG_Agent/0.1"
    service: AgentService | None = None

    # ---- 基础 -------------------------------------------------------------
    def log_message(self, fmt, *args):
        logger.debug("%s - %s", self.address_string(), fmt % args)

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8",
              headers: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict, headers: dict | None = None) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers)

    # ---- 认证 -------------------------------------------------------------
    TOKEN_COOKIE = "mcrag_token"

    def _token(self) -> str:
        raw = self.headers.get("Authorization") or ""
        if raw.lower().startswith("bearer "):
            return raw[7:].strip()
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.TOKEN_COOKIE:
                return value.strip()
        return ""

    def _user(self) -> dict | None:
        return self.service.auth.session_user(self._token())

    # ---- 会话归属 ---------------------------------------------------------
    def _owner(self) -> tuple[str, str | None]:
        """返回 (owner, 需要下发的 Set-Cookie)。

        登录用户按 user id 归属；未登录给一个匿名 UUID Cookie——
        这样不登录也能有多条自己的对话，而不会看到别人的。
        """
        user = self._user()
        if user:
            return f"u{user['id']}", None
        if ANON_SHARED:
            return "ashared", None
        raw = ""
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == ANON_COOKIE:
                raw = value.strip()
                break
        if len(raw) == 32 and all(ch in "0123456789abcdef" for ch in raw):
            return f"a{raw}", None
        # 同一个请求里可能问好几次（先登记会话、再流式生成）：这里要缓存，
        # 否则每次都会现编一个新 UUID，前一次登记的会话第二次就"不属于你"了。
        cached = getattr(self, "_anon_owner", "")
        if cached:
            return cached, None
        token = uuid.uuid4().hex
        self._anon_owner = f"a{token}"
        return (
            self._anon_owner,
            f"{ANON_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000"
            + ("; Secure" if self._cookie_secure() else ""),
        )

    def _session_owner(self, session_id: str) -> str:
        """确认这个会话归你（不存在就登记成你的）。不归你就 403。"""
        owner, _ = self._owner()
        try:
            self.service.memory.ensure_session(session_id, owner)
        except PermissionError:
            raise AuthError("这个会话不属于当前用户", 403, "session_forbidden")
        return owner

    # ---- 限流 -------------------------------------------------------------
    def _client_ip(self) -> str:
        """默认只认 TCP 对端；`MC_RAG_TRUST_PROXY=1` 时才信 X-Forwarded-For 的第一跳。

        默认不信转发头是有意的：随便加个头就能伪装 IP，限流等于没有。
        """
        if os.environ.get("MC_RAG_TRUST_PROXY") == "1":
            forwarded = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            if forwarded:
                return forwarded
        return self.client_address[0] if self.client_address else "unknown"

    def _rate_guard(self) -> bool:
        """会调大模型的接口先过闸：要求登录（可选）→ 超限直接 429，不进入业务逻辑。"""
        from agent import ratelimit

        user = self._user()
        if REQUIRE_LOGIN and user is None:
            self._json(
                401,
                {
                    "error": "login_required",
                    "message": "这个站点只对登录用户开放，请先注册或登录",
                },
            )
            return False
        decision = ratelimit.limiter().check(
            ip=self._client_ip(), user=str((user or {}).get("id") or "")
        )
        if decision.ok:
            return True
        retry = max(1, int(round(decision.retry_after)))
        logger.warning(
            "限流命中 scope=%s ip=%s user=%s retry_after=%ss",
            decision.scope, self._client_ip(), (user or {}).get("username"), retry,
        )
        self._json(
            429,
            {
                "error": "rate_limited",
                "message": f"请求太频繁（{decision.scope} 限制 {decision.limit} 次/{int(decision.window)} 秒），"
                           f"请 {retry} 秒后再试",
                **decision.to_dict(),
            },
            headers={"Retry-After": str(retry)},
        )
        return False

    def _require_user(self, role: str | None = None) -> dict:
        from store.auth import AuthError

        user = self._user()
        if user is None:
            raise AuthError("请先登录", 401, "login_required")
        if role and user["role"] != role:
            raise AuthError("权限不够", 403, "forbidden")
        return user

    def _cookie_secure(self) -> bool:
        """Cookie 要不要带 Secure。

        本机 HTTP 下加 Secure 浏览器直接不收 Cookie（登录会"成功但没登录"），
        所以默认不加；上 HTTPS（反代或自签）时用 MC_RAG_COOKIE_SECURE=1 打开，
        或者让反代带上 X-Forwarded-Proto: https 并把 MC_RAG_TRUST_PROXY=1。
        """
        if COOKIE_SECURE:
            return True
        if TRUST_PROXY:
            return (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https"
        return False

    def _cookie(self, token: str, max_age: int) -> str:
        cookie = f"{self.TOKEN_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
        return cookie + ("; Secure" if self._cookie_secure() else "")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _query(self) -> dict:
        from urllib.parse import parse_qs

        raw = self.path.split("?", 1)[1] if "?" in self.path else ""
        return {k: v[0] for k, v in parse_qs(raw).items() if v}

    # ---- 路由 -------------------------------------------------------------
    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            from agent.page import INDEX_HTML

            self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/health":
            self._json(200, self.service.health())
        elif path.startswith("/api/sessions/") and path.endswith("/history"):
            session_id = path[len("/api/sessions/"): -len("/history")]
            self._session_owner(session_id)
            turns = self.service.memory.history(session_id, limit=40)
            self._json(200, {
                "session_id": session_id,
                "turns": [{"role": t["role"], "content": t["content"], "gate": t.get("gate") or ""} for t in turns],
                "summary": self.service.memory.summary(session_id),
            })
        elif path == "/api/sessions":
            owner, cookie = self._owner()
            # 记忆落库走的是后台单写线程：这里先等它排空，保证"刚问完就能在列表里看到"。
            from agent import memorywriter

            memorywriter.writer().flush(timeout=2.0)
            sessions = self.service.memory.list_sessions(owner)
            headers = {"Set-Cookie": cookie} if cookie else None
            self._json(200, {"sessions": sessions, "owner": owner[0], "new": self.service.memory.new_session_id()},
                       headers=headers)
        elif path == "/api/ratelimit":
            from agent import ratelimit

            user = self._user()
            self._json(
                200,
                ratelimit.limiter().snapshot(
                    ip=self._client_ip(), user=str((user or {}).get("id") or "")
                ),
            )
        elif path == "/api/tools":
            self._json(200, {"tools": tools.schemas()})
        elif path == "/api/pending":
            self._json(200, {"total": pending.stats()["total"], "items": pending.load(limit=50)})
        elif path.startswith("/api/artifact/"):
            self._send_artifact(path[len("/api/artifact/") :])
        elif path == "/api/forum/meta":
            from store.forum import CATEGORIES, CATEGORY_LABELS

            self._json(
                200,
                {
                    "categories": [{"key": k, "label": CATEGORY_LABELS[k]} for k in CATEGORIES],
                    "counts": self.service.forum.count_posts(),
                    "user": self._user(),
                    "vision": self.service.health().get("services", {}).get("vision", False),
                },
            )
        elif path == "/api/notice":
            from agent import notice as notice_mod

            self._json(200, notice_mod.payload())
        elif path == "/api/avatars":
            from store.auth import avatar_palette

            self._json(200, {"avatars": avatar_palette()})
        elif path == "/api/me/favorites":
            user = self._user()
            if not user:
                self._json(401, {"error": "未登录", "code": "unauthorized"})
                return
            self._json(200, {"posts": self.service.forum.favorites_of(int(user["id"]))})
        elif path.startswith("/api/posts/") and path.endswith("/comments"):
            post_id = self._post_id(path, "/comments")
            if post_id is None:
                return
            self._json(200, {"comments": self.service.forum.list_comments(post_id)})
        elif path == "/api/posts":
            query = self._query()
            viewer = self._user()
            mine = query.get("mine") in ("1", "true")
            if mine and not viewer:
                self._json(401, {"error": "未登录", "code": "unauthorized"})
                return
            try:
                payload = self.service.list_posts(
                    status=query.get("status") or "published",
                    limit=min(max(int(query.get("limit") or 20), 1), 50),
                    offset=max(int(query.get("offset") or 0), 0),
                    category=query.get("category") or "",
                    viewer=viewer,
                    mine=mine,
                )
            except Exception as exc:  # noqa: BLE001 - 列表失败不该 500 掉整页
                logger.error("读取帖子列表失败：%s", exc)
                self._json(500, {"error": f"读取帖子失败：{exc}"})
                return
            self._json(200, payload)
        elif path.startswith("/api/posts/"):
            try:
                post_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self._json(400, {"error": "bad post id"})
                return
            viewer = self._user()
            try:
                post = self.service.forum.get_post(
                    post_id,
                    viewer_id=int(viewer["id"]) if viewer else None,
                    is_moderator=bool(viewer and viewer.get("role") == "moderator"),
                )
            except Exception as exc:  # noqa: BLE001
                from store.forum import ForumError

                if isinstance(exc, ForumError):
                    self._json(exc.status, {"error": exc.message, "code": exc.code})
                else:
                    self._json(500, {"error": str(exc)})
                return
            if post is None:
                self._json(404, {"error": "帖子不存在"})
                return
            self._json(200, {"post": post})
        elif path.startswith("/api/media/"):
            self._send_media(path[len("/api/media/") :])
        elif path == "/api/auth/me":
            user = self._user()
            self._json(200, {"user": user})
        elif path == "/dev/login":
            # 仅本地演示用：设 MC_RAG_DEV_AUTO_LOGIN=1 时才能用，默认关闭。
            import os
            from urllib.parse import parse_qs

            if os.environ.get("MC_RAG_DEV_AUTO_LOGIN") != "1":
                self._json(404, {"error": "not found"})
                return
            name = (parse_qs(self.path.split("?", 1)[1]).get("user") or [""])[0]
            admin = bool((parse_qs(self.path.split("?", 1)[1]).get("admin") or [""])[0])
            user = self.service.auth.find_user(name)
            if user is None:
                self._json(404, {"error": "no such user"})
                return
            token = self.service.auth._new_session(user["id"], ua="dev-login", ip=self.client_address[0])
            self.send_response(302)
            self.send_header("Location", "/?admin=1" if admin else "/")
            self.send_header("Set-Cookie", self._cookie(token, 3600))
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path == "/api/admin/users":
            from store.auth import AuthError

            try:
                self._require_user("moderator")
            except AuthError as exc:
                self._json(exc.status, {"error": exc.message, "code": exc.code})
                return
            query = self._query()
            limit = min(max(int(query.get("limit") or 50), 1), 200)
            offset = max(int(query.get("offset") or 0), 0)
            users = self.service.auth.list_users(limit=limit, offset=offset)
            self._json(
                200,
                {"total": self.service.auth.count_users(), "limit": limit, "offset": offset, "users": users},
            )
        else:
            self._json(404, {"error": "not found"})

    # ---- 账号 -------------------------------------------------------------
    def _handle_auth(self, path: str) -> None:
        """注册 / 登录 / 登出 / 改密码 / 审核员管人。"""
        from store.auth import AuthError

        auth = self.service.auth
        try:
            if path == "/api/auth/register":
                body = self._read_json()
                created = auth.create_user(
                    body.get("username") or "",
                    body.get("password") or "",
                    role="user",  # 自助注册只能是普通用户，审核员由管理员提升
                    display_name=(body.get("display_name") or "").strip(),
                )
                result = auth.login(body.get("username") or "", body.get("password") or "",
                                    ua=self.headers.get("User-Agent") or "", ip=self.client_address[0])
                self._json(
                    201,
                    {"user": result["user"], "token": result["token"], "expires_at": result["expires_at"]},
                    headers={"Set-Cookie": self._cookie(result["token"], 7 * 24 * 3600)},
                )
                return
            if path == "/api/auth/login":
                body = self._read_json()
                result = auth.login(
                    body.get("username") or "",
                    body.get("password") or "",
                    ua=self.headers.get("User-Agent") or "",
                    ip=self.client_address[0],
                )
                self._json(
                    200,
                    {"user": result["user"], "token": result["token"], "expires_at": result["expires_at"]},
                    headers={"Set-Cookie": self._cookie(result["token"], 7 * 24 * 3600)},
                )
                return
            if path == "/api/auth/avatar":
                user = self._user()
                if not user:
                    raise AuthError("先登录", 401, "unauthorized")
                body = self._read_json()
                updated = auth.set_avatar(int(user["id"]), body.get("avatar") or "")
                self._json(200, {"user": updated})
                return
            if path == "/api/auth/logout":
                auth.logout(self._token())
                self._json(
                    200,
                    {"ok": True},
                    headers={"Set-Cookie": f"{self.TOKEN_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
                )
                return
            if path == "/api/auth/password":
                user = self._require_user()
                body = self._read_json()
                auth.change_password(user["id"], body.get("old_password") or "", body.get("new_password") or "")
                self._json(
                    200,
                    {"ok": True, "note": "密码已修改，所有登录态已失效，请重新登录"},
                    headers={"Set-Cookie": f"{self.TOKEN_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
                )
                return

            # ---- 审核员操作：需要 moderator ----
            if path == "/api/admin/users":
                self._require_user("moderator")
                self._json(200, {"users": auth.list_users(limit=200)})
                return
            if path.startswith("/api/admin/users/"):
                moderator = self._require_user("moderator")
                rest = path[len("/api/admin/users/") :].split("/")
                if not rest or not rest[0].isdigit():
                    self._json(400, {"error": "用户 id 不对"})
                    return
                user_id = int(rest[0])
                action = rest[1] if len(rest) > 1 else ""
                body = self._read_json() if self.headers.get("Content-Length") else {}
                if action == "role":
                    if user_id == moderator["id"]:
                        self._json(400, {"error": "别改自己的角色，免得没人能管了"})
                        return
                    user = auth.set_role(user_id, body.get("role") or "")
                    self._json(200, {"user": user})
                    return
                if action == "disabled":
                    if user_id == moderator["id"]:
                        self._json(400, {"error": "不能停用自己"})
                        return
                    user = auth.set_disabled(user_id, bool(body.get("disabled")))
                    self._json(200, {"user": user})
                    return
                self._json(404, {"error": "not found"})
                return
            self._json(404, {"error": "not found"})
        except AuthError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})

    def _send_artifact(self, name: str) -> None:
        """下载生成的 zip —— 只允许 data/artifacts 下的文件名，拒绝路径穿越。"""
        import os
        from urllib.parse import unquote

        from agent import artifacts

        safe = os.path.basename(unquote(name))
        path = os.path.join(artifacts.ARTIFACT_DIR, safe)
        if not safe.endswith(".zip") or not os.path.isfile(path):
            self._json(404, {"error": "产物不存在或已清理"})
            return
        with open(path, "rb") as fh:
            data = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        path = self.path.split("?")[0]
        try:
            if path == "/api/admin/notice":
                self._handle_notice_admin()
            elif path.startswith("/api/auth/") or path.startswith("/api/admin/"):
                self._handle_auth(path)
            elif path == "/api/media":
                self._handle_upload()
            elif path == "/api/posts":
                if not self._rate_guard():
                    return
                self._handle_create_post()
            elif path.startswith("/api/posts/") and path.endswith("/moderate"):
                self._handle_moderate_post(path)
            elif path.startswith("/api/posts/") and path.endswith("/like"):
                self._handle_reaction(path, "like")
            elif path.startswith("/api/posts/") and path.endswith("/favorite"):
                self._handle_reaction(path, "favorite")
            elif path.startswith("/api/posts/") and path.endswith("/comments"):
                self._handle_add_comment(path)
            elif path == "/api/ask":
                if not self._rate_guard():
                    return
                self._handle_ask(stream=False)
            elif path == "/api/stream":
                if not self._rate_guard():
                    return
                self._handle_ask(stream=True)
            elif path == "/api/tool":
                body = self._read_json()
                name = body.get("name") or ""
                result = tools.call(name, body.get("arguments") or {})
                self._json(200, {"tool": name, "result": result})
            elif path == "/api/sessions":
                body = self._read_json()
                owner, cookie = self._owner()
                info = self.service.memory.create_session(owner, str(body.get("title") or "")[:60])
                headers = {"Set-Cookie": cookie} if cookie else None
                self._json(201, {"session": info}, headers=headers)
            elif path.startswith("/api/sessions/") and (path.endswith("/rename") or path.endswith("/delete")):
                body = self._read_json()
                action = path.rsplit("/", 1)[1]
                session_id = path[len("/api/sessions/"): -(len(action) + 1)]
                owner = self._session_owner(session_id)
                if action == "rename":
                    ok = self.service.memory.rename_session(session_id, owner, str(body.get("title") or "")[:60])
                    self._json(200 if ok else 404, {"ok": ok, "session_id": session_id})
                else:
                    ok = self.service.memory.delete_session(session_id, owner)
                    self._json(200 if ok else 404, {"ok": ok, "session_id": session_id})
            elif path == "/api/orchestrate":
                if not self._rate_guard():
                    return
                body = self._read_json()
                text = (body.get("text") or body.get("question") or "").strip()
                if not text:
                    self._json(400, {"error": "text 不能为空"})
                    return
                if len(text) > 400_000:
                    self._json(400, {"error": "输入过大（>400KB）"})
                    return
                session_id = (body.get("session_id") or "default").strip() or "default"
                owner = self._session_owner(session_id)
                self._json(200, self.service.orchestrate(text, session_id=session_id, owner=owner,
                                                         top_k=int(body.get("top_k") or 0)))
            elif path == "/api/loop":
                if not self._rate_guard():
                    return
                body = self._read_json()
                text = (body.get("text") or body.get("question") or "").strip()
                if not text:
                    self._json(400, {"error": "text 不能为空"})
                    return
                if len(text) > 4000:
                    self._json(400, {"error": "问题别超过 4000 字"})
                    return
                session_id = (body.get("session_id") or "default").strip() or "default"
                steps = int(body.get("max_steps") or 4)
                owner = self._session_owner(session_id)
                self._json(200, self.service.loop(text, session_id=session_id, owner=owner,
                                                 max_steps=max(1, min(steps, 6))))
            elif path == "/api/create":
                if not self._rate_guard():
                    return
                body = self._read_json()
                text = (body.get("text") or body.get("question") or "").strip()
                if not text:
                    self._json(400, {"error": "text 不能为空"})
                    return
                if len(text) > 4000:
                    self._json(400, {"error": "需求描述别超过 4000 字"})
                    return
                session_id = (body.get("session_id") or "default").strip() or "default"
                owner = self._session_owner(session_id)
                self._json(200, self.service.create(text, session_id=session_id, owner=owner))
            elif path == "/api/logcheck":
                body = self._read_json()
                text = (body.get("text") or "").strip()
                from agent import logcheck

                verdict = logcheck.classify(text)
                verdict["explain"] = logcheck.explain(verdict)
                self._json(200, verdict)
            elif path == "/api/diagnose":
                if not self._rate_guard():
                    return
                body = self._read_json()
                report = (body.get("report") or body.get("crash") or "").strip()
                if len(report) < 50:
                    self._json(400, {"error": "report 太短，像是没粘上完整日志", "code": "too_short"})
                    return
                if len(report) > 400_000:
                    self._json(400, {"error": "日志过大（>400KB），请只粘崩溃报告本体", "code": "too_large"})
                    return
                # 先确认这是不是 Minecraft 的日志：不是就直接挡掉，别烧模型
                from agent import logcheck

                verdict = logcheck.classify(report)
                if not verdict["is_mc"]:
                    logger.info("拒收非 MC 日志：score=%s negatives=%s", verdict["score"], verdict["negatives"])
                    self._json(422, {
                        "error": logcheck.explain(verdict),
                        "code": "not_minecraft_log",
                        "verdict": verdict,
                    })
                    return
                session_id = (body.get("session_id") or "default").strip() or "default"
                owner = self._session_owner(session_id)
                result = self.service.diagnose(report, session_id=session_id, owner=owner)
                result["verdict"] = verdict
                self._json(200, result)
            else:
                self._json(404, {"error": "not found"})
        except AuthError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:  # 不让服务因为一次请求崩掉
            logger.error("处理请求失败：%s\n%s", exc, traceback.format_exc())
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    # ---- 论坛 -------------------------------------------------------------
    def _handle_upload(self) -> None:
        from agent.media import MediaError

        user = self._require_user()
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self._json(400, {"error": "空文件"})
            return
        if length > 12 * 1024 * 1024:
            self._json(413, {"error": "文件超过 12 MB"})
            return
        filename = self.headers.get("X-Filename") or ""
        if filename:
            from urllib.parse import unquote

            filename = unquote(filename)
        data = self.rfile.read(length)
        try:
            media = self.service.upload_media(user, filename, data, self.headers.get("Content-Type") or "")
        except MediaError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})
            return
        self._json(201, {"media": media})

    def _handle_create_post(self) -> None:
        from store.forum import ForumError

        user = self._require_user()
        body = self._read_json()
        media_ids = body.get("media_ids") or []
        if not isinstance(media_ids, list):
            self._json(400, {"error": "media_ids 必须是数组"})
            return
        try:
            payload = self.service.submit_post(
                user,
                title=str(body.get("title") or ""),
                body=str(body.get("body") or ""),
                category=str(body.get("category") or "general"),
                media_ids=[int(x) for x in media_ids][:8],
            )
        except ForumError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})
            return
        self._json(201, payload)

    def _handle_moderate_post(self, path: str) -> None:
        from store.auth import AuthError
        from store.forum import ForumError

        try:
            admin = self._require_user("moderator")
        except AuthError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})
            return
        try:
            post_id = int(path.rsplit("/", 2)[-2])
        except (ValueError, IndexError):
            self._json(400, {"error": "bad post id"})
            return
        body = self._read_json()
        try:
            post = self.service.moderate_post(
                admin, post_id, str(body.get("action") or ""), str(body.get("reason") or "")
            )
        except ForumError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})
            return
        self._json(200, {"post": post})

    def _handle_notice_admin(self) -> None:
        """审核员改浮窗内容：农历 / 公告文字 / 关闭。"""
        from agent import notice as notice_mod
        from store.auth import AuthError

        try:
            admin = self._require_user("moderator")
        except AuthError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})
            return
        body = self._read_json()
        try:
            notice_mod.save(body)
        except notice_mod.NoticeError as exc:
            self._json(400, {"error": str(exc), "code": "bad_notice"})
            return
        logger.info("浮窗已更新：%s（by %s）", body.get("mode"), admin["username"])
        self._json(200, notice_mod.payload())

    @staticmethod
    def _post_id(path: str, suffix: str) -> int | None:
        raw = path[: -len(suffix)].rsplit("/", 1)[-1]
        try:
            return int(raw)
        except ValueError:
            return None

    def _handle_reaction(self, path: str, kind: str) -> None:
        from store.forum import ForumError

        user = self._user()
        if not user:
            self._json(401, {"error": "先登录再操作", "code": "unauthorized"})
            return
        suffix = f"/{kind}"
        post_id = self._post_id(path, suffix)
        if post_id is None:
            self._json(400, {"error": "bad post id"})
            return
        try:
            if kind == "like":
                result = self.service.forum.toggle_like(post_id, int(user["id"]))
            else:
                result = self.service.forum.toggle_favorite(post_id, int(user["id"]))
        except ForumError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})
            return
        self._json(200, result)

    def _handle_add_comment(self, path: str) -> None:
        from store.forum import ForumError

        user = self._user()
        if not user:
            self._json(401, {"error": "先登录再评论", "code": "unauthorized"})
            return
        post_id = self._post_id(path, "/comments")
        if post_id is None:
            self._json(400, {"error": "bad post id"})
            return
        body = self._read_json()
        try:
            comment = self.service.forum.add_comment(post_id, int(user["id"]), str(body.get("body") or ""))
        except ForumError as exc:
            self._json(exc.status, {"error": exc.message, "code": exc.code})
            return
        self._json(201, {"comment": comment})

    def _send_media(self, raw_id: str) -> None:
        from agent.media import MediaError
        from agent import media as mediakit

        try:
            media_id = int(raw_id.split("?")[0])
        except ValueError:
            self._json(400, {"error": "bad media id"})
            return
        item = self.service.forum.get_media(media_id)
        if item is None:
            self._json(404, {"error": "附件不存在"})
            return
        post_id = item.get("post_id")
        if not post_id:
            self._json(404, {"error": "附件还没挂到帖子上"})
            return
        viewer = self._user()
        is_mod = bool(viewer and viewer.get("role") == "moderator")
        post = self.service.forum.get_post(post_id, viewer_id=int(viewer["id"]) if viewer else None, is_moderator=is_mod)
        if post is None or (post["status"] != "published" and not is_mod and post["author_id"] != (viewer or {}).get("id")):
            self._json(403, {"error": "没有权限查看这个附件"})
            return
        try:
            data = mediakit.read(item["path"])
        except MediaError as exc:
            self._json(exc.status, {"error": exc.message})
            return
        mime = item.get("mime") or mediakit.guess_mime(item["path"])
        inline = mime.startswith("image/") or mime == "application/pdf"
        headers = {"Content-Disposition": f'{"inline" if inline else "attachment"}; filename="attachment{Path(item["path"]).suffix}"'}
        self._send(200, data, mime, headers=headers)

    def _handle_ask(self, stream: bool) -> None:
        body = self._read_json()
        question = (body.get("question") or body.get("q") or "").strip()
        if not question:
            self._json(400, {"error": "question 不能为空"})
            return
        if len(question) > MAX_QUESTION:
            self._json(400, {"error": f"问题过长（>{MAX_QUESTION} 字）"})
            return
        session_id = (body.get("session_id") or body.get("session") or "default").strip() or "default"
        use_fqa = body.get("use_fqa")
        top_k = int(body.get("top_k") or 0)
        owner = self._session_owner(session_id)

        if not stream:
            self._json(200, self.service.answer(question, session_id=session_id, use_fqa=use_fqa, top_k=top_k,
                                                owner=owner))
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        # 必须显式 close：用 keep-alive 时浏览器/客户端读到 done 之后还在等下一帧，
        # 表现就是"答案出完了但页面一直转圈"。
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        try:
            owner = self._session_owner(session_id)
            for event in self.service.stream(question, session_id=session_id, use_fqa=use_fqa, top_k=top_k,
                                             owner=owner):
                payload = json.dumps(event, ensure_ascii=False)
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            logger.info("客户端断开连接")
        except Exception as exc:
            logger.error("流式生成失败：%s", exc)
            try:
                self.wfile.write(f"data: {json.dumps({'type': 'error', 'error': str(exc)}, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
            except OSError:
                pass


class _Server(ThreadingHTTPServer):
    """线程池模型：一个请求一个线程。SSE 会一直占着一个线程直到答完，所以：
    - daemon_threads：主进程退出不必等长连接
    - request_queue_size：默认 5 太小，并发一高就 Connection refused
    """

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


def make_server(host: str = "", port: int = 0, service: AgentService | None = None) -> ThreadingHTTPServer:
    svc = service or AgentService()
    handler = type("BoundHandler", (Handler,), {"service": svc})
    return _Server((host or config.HOST, port or config.PORT), handler)


def serve() -> None:
    server = make_server()
    host, port = server.server_address[:2]
    logger.info("MC_RAG Agent 已启动：http://%s:%s", host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("收到中断，关闭服务")
    finally:
        server.server_close()


if __name__ == "__main__":
    from base.logger import setup_logger

    setup_logger(logger_file=config.LOG_FILE)
    serve()
