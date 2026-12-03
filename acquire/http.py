"""
    礼貌 HTTP 客户端：acquire/http.py

    只用标准库 urllib（沙箱里 curl 的 schannel 不可用，第三方包装不上）。
    职责：
        1. 统一 UA、超时、gzip
        2. 请求间隔限速（request_delay）
        3. 429/5xx 指数退避重试，尊重 Retry-After
        4. robots.txt 校验（该站禁止 /api.php，只允许 /w/ 页面）
        5. 可选把原始 HTML 落盘缓存，便于离线复现
"""
import gzip
import hashlib
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser

from base.logger import logger

DEFAULT_UA = "MC-RAG/0.1 (educational RAG data acquisition; contact: local)"
RETRY_STATUS = {429, 500, 502, 503, 504}


class FetchError(Exception):
    def __init__(self, message, status=None, url=None):
        super().__init__(message)
        self.status = status
        self.url = url

    def __str__(self):
        base = super().__str__()
        if self.status is not None:
            prefix = "" if base.startswith(f"HTTP {self.status}") else f"[HTTP {self.status}] "
            base = prefix + base
        return f"{base} ({self.url})" if self.url else base


class Response:
    __slots__ = ("url", "status", "text", "headers")

    def __init__(self, url, status, text, headers=None):
        self.url = url
        self.status = status
        self.text = text
        self.headers = headers or {}


class HttpClient:
    def __init__(self, base_url, user_agent=DEFAULT_UA, delay=1.0, timeout=30.0,
                 retries=3, respect_robots=True, cache_dir=None, lang="zh"):
        self.base_url = base_url.rstrip("/")
        self.user_agent = user_agent
        self.delay = max(0.0, float(delay))
        self.timeout = float(timeout)
        self.retries = int(retries)
        self.respect_robots = respect_robots
        self.cache_dir = cache_dir
        self.lang = lang

        self._last_request = 0.0
        self._robots = None
        self._robots_loaded = False

        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

    # ------------------------------------------------------------------ #
    # robots
    # ------------------------------------------------------------------ #
    def _load_robots(self):
        if self._robots_loaded:
            return self._robots
        self._robots_loaded = True
        url = self.base_url + "/robots.txt"
        parser = urllib.robotparser.RobotFileParser()
        parser.set_url(url)
        try:
            text = self._request(url, allow_robots=False).text
            parser.parse(text.splitlines())
            logger.info("robots.txt 加载成功：%s", url)
        except Exception as exc:  # robots 拿不到时保守放行 /w/ 页面
            logger.warning("robots.txt 获取失败（%s），按放行处理：%s", exc, url)
            parser.parse(["User-agent: *", "Allow: /"])
        self._robots = parser
        return parser

    def can_fetch(self, url):
        if not self.respect_robots:
            return True
        parser = self._load_robots()
        return parser.can_fetch(self.user_agent, url)

    # ------------------------------------------------------------------ #
    # 限速
    # ------------------------------------------------------------------ #
    def _throttle(self):
        if self.delay <= 0:
            return
        elapsed = time.time() - self._last_request
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)

    # ------------------------------------------------------------------ #
    # 单次请求（不含重试）
    # ------------------------------------------------------------------ #
    def _request_once(self, url):
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
            "Accept-Encoding": "gzip",
            "Connection": "close",
        }
        req = urllib.request.Request(url, headers=headers)
        self._throttle()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                encoding = (resp.headers.get("Content-Encoding") or "").lower()
                if "gzip" in encoding:
                    raw = gzip.decompress(raw)
                charset = resp.headers.get_content_charset() or "utf-8"
                text = raw.decode(charset, errors="replace")
                self._last_request = time.time()
                return Response(resp.geturl(), resp.status, text, dict(resp.headers))
        except urllib.error.HTTPError as exc:
            self._last_request = time.time()
            raise FetchError(f"HTTP {exc.code}{self._error_hint(exc)}",
                             status=exc.code, url=url) from exc
        except urllib.error.URLError as exc:
            self._last_request = time.time()
            raise FetchError(f"网络错误：{exc.reason}", url=url) from exc
        except TimeoutError as exc:
            self._last_request = time.time()
            raise FetchError("请求超时", url=url) from exc

    @staticmethod
    def _error_hint(exc):
        """从错误响应里抠一行可读提示（404 页面是 HTML，还可能是 gzip，别把二进制写进日志）。"""
        try:
            raw = exc.read()
            if "gzip" in (exc.headers.get("Content-Encoding") or "").lower():
                raw = gzip.decompress(raw)
            text = raw.decode("utf-8", errors="replace")
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s+", " ", text).strip()
            return f" {text[:120]}" if text else ""
        except Exception:
            return ""

    # ------------------------------------------------------------------ #
    # 带重试的请求
    # ------------------------------------------------------------------ #
    def _request(self, url, allow_robots=True):
        if allow_robots and not self.can_fetch(url):
            raise FetchError("被 robots.txt 禁止", status=403, url=url)

        last_error = None
        for attempt in range(self.retries + 1):
            try:
                return self._request_once(url)
            except FetchError as exc:
                last_error = exc
                retryable = exc.status is None or exc.status in RETRY_STATUS
                if not retryable or attempt >= self.retries:
                    raise
                wait = min(2 ** attempt + random.uniform(0, 0.5), 30.0)
                logger.warning("请求失败（%s），%.1fs 后重试 %d/%d：%s",
                               exc, wait, attempt + 1, self.retries, url)
                time.sleep(wait)
        raise last_error

    # ------------------------------------------------------------------ #
    # 对外接口
    # ------------------------------------------------------------------ #
    def get(self, url_or_path):
        url = url_or_path
        if not url.startswith("http"):
            url = urllib.parse.urljoin(self.base_url + "/", url_or_path.lstrip("/"))

        if self.cache_dir:
            cached = self._read_cache(url)
            if cached is not None:
                logger.debug("命中缓存：%s", url)
                return Response(url, 200, cached["text"], cached.get("headers"))

        resp = self._request(url)
        if self.cache_dir:
            self._write_cache(url, resp)
        return resp

    # ------------------------------------------------------------------ #
    # 缓存
    # ------------------------------------------------------------------ #
    def _cache_path(self, url):
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return os.path.join(self.cache_dir, key + ".html")

    def _read_cache(self, url):
        path = self._cache_path(url)
        if not os.path.exists(path):
            return None
        try:
            with open(path, encoding="utf-8") as f:
                return {"text": f.read()}
        except OSError:
            return None

    def _write_cache(self, url, resp):
        path = self._cache_path(url)
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"<!-- url: {url} -->\n")
                f.write(resp.text)
        except OSError as exc:
            logger.warning("写缓存失败：%s", exc)


if __name__ == "__main__":
    client = HttpClient("https://zh.minecraft.wiki", delay=1.0)
    page = client.get("/w/方块")
    print(page.status, len(page.text))
    print("api allowed?", client.can_fetch("https://zh.minecraft.wiki/api.php?action=query"))
    print("page allowed?", client.can_fetch("https://zh.minecraft.wiki/w/方块"))
