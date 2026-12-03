"""DashScope 文本重排（gte-rerank-v2）客户端。

接口形式和 OpenAI 兼容的那几个不一样，是独立的 ``/api/v1/services/rerank/text-rerank``：

    POST {
      "model": "gte-rerank-v2",
      "input": {"query": "...", "documents": ["...", "..."]},
      "parameters": {"return_documents": false, "top_n": 10}
    }
    → {"output": {"results": [{"index": 0, "relevance_score": 0.94}, ...]}}

``index`` 是**输入文档数组的下标**，不是排序名次 —— 调用方要用它映射回自己的候选列表。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
DEFAULT_MODEL = "gte-rerank-v2"
DEFAULT_LOCAL_URL = "http://127.0.0.1:8101/rerank"
RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class RerankError(RuntimeError):
    """重排接口调用失败。"""

    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


class DashScopeReranker:
    """把候选片段按"和问题的相关度"重新排序。"""

    def __init__(
        self,
        api_key: str = "",
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        timeout: int = 60,
        retries: int = 3,
        batch_size: int = 50,
    ):
        if not api_key:
            raise RerankError("缺少重排 API key（环境变量 DASHSCOPE_API_KEY / MC_RAG_RERANK_KEY）")
        self.api_key = api_key
        self.base_url = base_url
        self.model = model
        self.timeout = timeout
        self.retries = retries
        self.batch_size = batch_size

    # -- HTTP ---------------------------------------------------------------
    def _post(self, payload: dict) -> dict:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        last_error = ""
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(self.base_url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")[:500]
                if exc.code in RETRY_STATUS and attempt < self.retries:
                    last_error = f"HTTP {exc.code}: {body}"
                    time.sleep(min(2**attempt + 0.3, 20))
                    continue
                raise RerankError(f"重排接口返回 HTTP {exc.code}：{body}", status=exc.code, body=body) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.retries:
                    last_error = str(exc)
                    time.sleep(min(2**attempt + 0.3, 20))
                    continue
                raise RerankError(f"重排接口不可用：{exc}") from exc
        raise RerankError(f"重排接口重试耗尽：{last_error}")

    # -- API ----------------------------------------------------------------
    def rerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[tuple[int, float]]:
        """返回 ``[(原始下标, 相关度分数), ...]``，按分数从高到低。

        分数是模型给的 0~1 相关度，直接拿来排序即可；跨请求之间不可比（不同问题不同分布）。
        """
        if not documents:
            return []
        ranked: list[tuple[int, float]] = []
        for start in range(0, len(documents), self.batch_size):
            batch = documents[start : start + self.batch_size]
            payload = {
                "model": self.model,
                "input": {"query": query, "documents": batch},
                "parameters": {"return_documents": False, "top_n": len(batch)},
            }
            data = self._post(payload)
            results = ((data.get("output") or {}).get("results")) or []
            if not results:
                raise RerankError(f"重排接口没有返回结果：{str(data)[:200]}")
            for item in results:
                index = int(item.get("index", -1))
                if index < 0 or index >= len(batch):
                    continue
                ranked.append((start + index, float(item.get("relevance_score", 0.0))))
        ranked.sort(key=lambda pair: pair[1], reverse=True)
        if top_n:
            ranked = ranked[:top_n]
        return ranked


class LocalReranker:
    """本地 ``bge-reranker-large``（跑在 GPU 上，由 scripts/serve_local_rerank.py 提供 HTTP）。

    为什么走 HTTP：主工程是 Python 3.12，装不了 torch；模型必须在 conda 的 3.12 环境里跑。
    接口刻意做成 DashScope 的形状，解析逻辑与 ``DashScopeReranker`` 一致。
    """

    def __init__(self, base_url: str = DEFAULT_LOCAL_URL, timeout: int = 120, retries: int = 2):
        self.base_url = base_url
        self.timeout = timeout
        self.retries = retries

    def rerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[tuple[int, float]]:
        if not documents:
            return []
        payload = {"query": query, "documents": documents}
        if top_n:
            payload["top_n"] = top_n
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        last_error = ""
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(self.base_url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    body = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:300]
                raise RerankError(f"本地重排返回 HTTP {exc.code}：{detail}", status=exc.code, body=detail) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.retries:
                    last_error = str(exc)
                    time.sleep(min(2**attempt + 0.3, 10))
                    continue
                raise RerankError(
                    f"本地重排服务不可用（{self.base_url}）：{exc}；"
                    "先跑 scripts/serve_local_rerank.py"
                ) from exc
        else:
            raise RerankError(f"本地重排重试耗尽：{last_error}")

        results = ((body.get("output") or {}).get("results")) or []
        if not results:
            raise RerankError(f"本地重排没有返回结果：{str(body)[:200]}")
        ranked = [(int(item.get("index", -1)), float(item.get("relevance_score", 0.0)))
                  for item in results]
        ranked = [(i, s) for i, s in ranked if 0 <= i < len(documents)]
        ranked.sort(key=lambda pair: pair[1], reverse=True)
        if top_n:
            ranked = ranked[:top_n]
        return ranked


LISTWISE_PROMPT = """你在给一个 Minecraft 知识问答系统做检索重排。

用户问题：
{query}

候选资料（每条以 [编号] 开头）：
{documents}

请按"能否直接回答这个问题的程度"从高到低排序，只输出编号数组，不要解释，不要输出正文。
格式示例：[3, 1, 7]
要求：
- 只要问题问的是某个方块/物品/机制的用法，优先选讲该主题的条目，附带提到的不算；
- 标题和问题用词一致、内容确实是操作步骤或数值的排在前面；
- 最多输出 {top_n} 个编号。"""


class LLMReranker:
    """用对话模型做 listwise 重排（一次调用排一批候选）。

    DashScope 的 ``gte-rerank`` 免费额度很容易用光（几十次评测就见底），
    而问答链路本来就有 DeepSeek key，所以留一条纯 LLM 的重排路线：
    一次请求把 20 个候选按相关性排好，成本约 3k tokens/问。
    """

    def __init__(self, chat_client, max_candidates: int = 20, snippet_chars: int = 400):
        self.chat = chat_client
        self.max_candidates = max_candidates
        self.snippet_chars = snippet_chars

    def rerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[tuple[int, float]]:
        if not documents:
            return []
        pool = documents[: self.max_candidates]
        lines: list[str] = []
        for index, document in enumerate(pool, start=1):
            snippet = " ".join((document or "").split())[: self.snippet_chars]
            lines.append(f"[{index}] {snippet}")
        prompt = LISTWISE_PROMPT.format(
            query=query,
            documents="\n".join(lines),
            top_n=min(len(pool), top_n or len(pool)),
        )
        result = self.chat.chat(
            [
                {"role": "system", "content": "你只输出 JSON 数组，例如 [2, 7, 1]。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
        )
        order = self._parse_order(result.get("text") or "", len(pool))
        ranked = [(index - 1, 1.0 / (rank + 1)) for rank, index in enumerate(order)]
        seen = {index for index, _score in ranked}
        # 没被模型点到的候选排在后面，保持原顺序，避免"漏选"直接丢掉召回
        for index in range(len(documents)):
            if index not in seen:
                ranked.append((index, 0.0))
        if top_n:
            ranked = ranked[:top_n]
        return ranked

    @staticmethod
    def _parse_order(text: str, limit: int) -> list[int]:
        import re

        numbers: list[int] = []
        for match in re.findall(r"\d+", text):
            value = int(match)
            if 1 <= value <= limit and value not in numbers:
                numbers.append(value)
        return numbers
