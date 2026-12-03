"""
    Minecraft Wiki 适配：acquire/wiki.py

    只做三件事：
        1. 标题 -> /w/ URL
        2. 抓页面 + 从 HTML 里抠元数据（revision id、分类、真实标题）
        3. 暴露给上层的 fetch() 结果对象
    注意：该站 robots.txt 禁用 api.php，所以这里完全走普通页面。
"""
import re
import urllib.parse

from acquire.http import FetchError

# MediaWiki 会在页面里内嵌 mw.config 的 JSON，这里按字段精确抠，避免引 bs4
RE_REVISION = re.compile(r'"wgCurRevisionId"\s*:\s*(\d+)')
RE_PAGE_NAME = re.compile(r'"wgPageName"\s*:\s*"((?:[^"\\]|\\.)*)"')
RE_ARTICLE_ID = re.compile(r'"wgArticleId"\s*:\s*(\d+)')
RE_NAMESPACE = re.compile(r'"wgNamespaceNumber"\s*:\s*(-?\d+)')
RE_CATEGORIES = re.compile(r'"wgCategories"\s*:\s*\[(.*?)\]', re.S)
RE_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')


class WikiPage:
    __slots__ = ("title", "url", "html", "revision_id", "article_id",
                 "namespace", "categories", "requested_title")

    def __init__(self, title, url, html, revision_id=None, article_id=None,
                 namespace=None, categories=None, requested_title=None):
        self.title = title
        self.url = url
        self.html = html
        self.revision_id = revision_id
        self.article_id = article_id
        self.namespace = namespace
        self.categories = categories or []
        self.requested_title = requested_title

    def __repr__(self):
        return f"<WikiPage {self.title!r} rev={self.revision_id} cats={len(self.categories)}>"


class MinecraftWiki:
    def __init__(self, http_client, base_url=None):
        self.http = http_client
        self.base_url = (base_url or http_client.base_url).rstrip("/")

    # ------------------------------------------------------------------ #
    # URL
    # ------------------------------------------------------------------ #
    def page_url(self, title):
        title = title.strip().replace(" ", "_")
        return f"{self.base_url}/w/{urllib.parse.quote(title, safe='')}"

    def category_url(self, name, pagefrom=None):
        base = f"{self.base_url}/w/Category:{urllib.parse.quote(name.strip(), safe='')}"
        if pagefrom:
            query = urllib.parse.urlencode({"pagefrom": pagefrom, "variant": "zh-cn"})
            return f"{base}?{query}"
        return base

    # ------------------------------------------------------------------ #
    # 抓取
    # ------------------------------------------------------------------ #
    def fetch(self, title):
        url = self.page_url(title)
        resp = self.http.get(url)
        return self.parse(title, resp.text, resp.url)

    def get_html(self, url):
        return self.http.get(url).text

    # ------------------------------------------------------------------ #
    # 解析元数据
    # ------------------------------------------------------------------ #
    @staticmethod
    def parse(title, html, final_url=None):
        revision = RE_REVISION.search(html)
        article = RE_ARTICLE_ID.search(html)
        namespace = RE_NAMESPACE.search(html)
        page_name = RE_PAGE_NAME.search(html)

        categories = []
        cat_match = RE_CATEGORIES.search(html)
        if cat_match:
            categories = [m.group(1) for m in RE_QUOTED.finditer(cat_match.group(1))]

        real_title = title
        if page_name:
            real_title = page_name.group(1).replace("_", " ")

        return WikiPage(
            title=real_title,
            url=final_url or "",
            html=html,
            revision_id=int(revision.group(1)) if revision else None,
            article_id=int(article.group(1)) if article else None,
            namespace=int(namespace.group(1)) if namespace else None,
            categories=categories,
            requested_title=title,
        )


if __name__ == "__main__":
    import sys
    sys.path.insert(0, ".")
    from acquire.http import HttpClient

    client = HttpClient("https://zh.minecraft.wiki", delay=1.0)
    wiki = MinecraftWiki(client)
    page = wiki.fetch("方块")
    print(page)
    print(page.categories[:5])
