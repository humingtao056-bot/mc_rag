"""
    Modrinth 抓取：acquire/modrinth.py

    Modrinth 是 Minecraft 模组/光影/资源包的托管平台，开放 API v2（无需 key）。
    适合补 Minecraft Wiki 没有的内容：光影包（shader）、资源包（resourcepack）、整合包。

    公开 API 的限制：300 请求 / 分钟，用 /v2/search 分页列出项目，再逐个取 /v2/project/<id>
    拿介绍正文（body，Markdown）。介绍正文就是"这个光影包是什么、怎么装、有什么特性"。
"""
import json
import urllib.parse

from acquire.markdown import clean_markdown, markdown_headings

API_BASE = "https://api.modrinth.com"
SITE_BASE = "https://modrinth.com"

# 页面类型 -> (站点路径, doc_type)
PROJECT_TYPES = {
    "shader": ("shaders", "shader"),
    "resourcepack": ("resourcepacks", "resourcepack"),
    "modpack": ("modpacks", "modpack"),
}


class ModrinthPage:
    """一个 Modrinth 项目，字段与 WikiPage 对齐，便于复用同一条流水线。"""

    __slots__ = ("doc_key", "doc_type", "title", "url", "html", "categories",
                 "revision_id", "article_id", "namespace", "project_id", "summary")

    def __init__(self, doc_key, doc_type, title, url, body, categories=None,
                 project_id=None, summary=""):
        self.doc_key = doc_key
        self.doc_type = doc_type
        self.title = title
        self.url = url
        self.html = body or ""  # 这里放的是 Markdown 原文，交给 MarkdownCleaner
        self.categories = list(categories or [])
        self.revision_id = None
        self.article_id = None
        self.namespace = None
        self.project_id = project_id
        self.summary = summary


class ModrinthSite:
    def __init__(self, http_client, api_base=API_BASE):
        self.http = http_client
        self.api_base = (api_base or API_BASE).rstrip("/")

    # ------------------------------------------------------------------ #
    # 枚举
    # ------------------------------------------------------------------ #
    def search(self, project_type, offset=0, limit=100):
        facets = json.dumps([[f"project_type:{project_type}"]])
        url = (f"{self.api_base}/v2/search?limit={limit}&offset={offset}"
               f"&facets={urllib.parse.quote(facets)}")
        return json.loads(self.http.get(url).text)

    def iter_keys(self, project_type, limit=None, offset=0):
        """产出 "shader:<project_id>" 形式的标识。"""
        total = None
        fetched = 0
        while True:
            data = self.search(project_type, offset=offset, limit=100)
            hits = data.get("hits", [])
            total = data.get("total_hits", total)
            if not hits:
                break
            for hit in hits:
                yield f"{project_type}:{hit['project_id']}"
                fetched += 1
                if limit and fetched >= limit:
                    return
            offset += len(hits)
            if total is not None and offset >= total:
                break

    # ------------------------------------------------------------------ #
    # 单页
    # ------------------------------------------------------------------ #
    def page_url(self, key):
        project_type, project_id = self._split(key)
        return f"{self.api_base}/v2/project/{project_id}"

    def fetch(self, key):
        project_type, project_id = self._split(key)
        url = self.page_url(key)
        data = json.loads(self.http.get(url).text)
        return self.parse(key, data, url)

    def get_html(self, url):
        return self.http.get(url).text

    @staticmethod
    def _split(key):
        project_type, _, project_id = str(key).partition(":")
        if project_type not in PROJECT_TYPES or not project_id:
            raise ValueError(f"无法识别的 Modrinth 标识：{key!r}（应为 shader:<id>）")
        return project_type, project_id

    @classmethod
    def parse(cls, key, data, final_url=None):
        project_type, project_id = cls._split(key)
        slug = data.get("slug") or project_id
        path, doc_type = PROJECT_TYPES[project_type]
        title = data.get("title") or slug
        body = data.get("body") or ""

        categories = []
        categories.extend(data.get("categories") or [])
        categories.extend(data.get("loaders") or [])
        if data.get("client_side") == "required":
            categories.append("客户端")

        return ModrinthPage(
            doc_key=f"{doc_type}:{slug}",
            doc_type=doc_type,
            title=title,
            url=f"{SITE_BASE}/{path}/{slug}",
            body=body,
            categories=list(dict.fromkeys(str(tag) for tag in categories if tag)),
            project_id=project_id,
            summary=(data.get("description") or "").strip(),
        )


class MarkdownCleaner:
    """把 Markdown 正文洗成纯文本，接口和 HtmlCleaner 一致。"""

    def clean(self, html, title=None, page=None):
        text = clean_markdown(html or "")
        return {
            "text": text,
            "headings": markdown_headings(text),
            "table_count": text.count("\n|"),
        }
