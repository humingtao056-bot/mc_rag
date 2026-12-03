"""
    枚举：acquire/enumerate.py

    两种来源：

    1) SitemapWalker（默认，推荐）
       robots.txt 里公布了 sitemap：
           https://zh.minecraft.wiki/images/sitemaps/index.xml
       按命名空间分成 NS_0-0.xml（正文）、NS_10-0.xml（模板）等，正文条目一份就够。
       优点：完整、稳定、robots 明确允许，不受分类单页 200 条的限制。

    2) CategoryWalker（按分类定向抓取）
       /w/Category:<名字> 的 #mw-subcategories 做 BFS 展开子分类，
       #mw-pages 取条目。注意 robots.txt 明确 Disallow 了 /*?pagefrom=，
       所以分页翻不了，每个分类最多拿到第一页（约 200 条）。
"""
import re
import urllib.parse

from acquire.dom import parse_html
from base.logger import logger

DEFAULT_NAMESPACES = {
    "category", "file", "image", "template", "module", "mediawiki", "help",
    "user", "draft", "talk", "special", "bucket", "minecraft wiki", "data",
    "widget", "gadget", "timedtext", "geojson", "media", "project",
}

RE_LOC = re.compile(r"<loc>([^<]+)</loc>")
RE_LASTMOD = re.compile(r"<lastmod>([^<]+)</lastmod>")
RE_NS_FILE = re.compile(r"NS_(\d+)-\d+\.xml$")


# ---------------------------------------------------------------------- #
# 1) sitemap 枚举
# ---------------------------------------------------------------------- #
class SitemapWalker:
    def __init__(self, wiki, namespaces=(0,)):
        self.wiki = wiki
        self.base_url = wiki.base_url.rstrip("/")
        self.namespaces = {int(ns) for ns in namespaces}

    def index_url(self):
        return f"{self.base_url}/images/sitemaps/index.xml"

    def sitemap_files(self):
        """返回 [(namespace_id, url)]，只保留请求的命名空间。"""
        text = self.wiki.http.get(self.index_url()).text
        files = []
        for loc in RE_LOC.findall(text):
            match = RE_NS_FILE.search(loc)
            if not match:
                continue
            ns_id = int(match.group(1))
            if ns_id in self.namespaces:
                files.append((ns_id, loc))
        return files

    @staticmethod
    def _title_from_loc(loc):
        path = urllib.parse.urlparse(loc).path
        if "/w/" not in path:
            return None
        raw = path.split("/w/", 1)[1]
        title = urllib.parse.unquote(raw).replace("_", " ").strip()
        return title or None

    def iter_titles(self, limit=None, skip_prefixes=()):
        skip = [p.rstrip(":").lower() + ":" for p in skip_prefixes or []]
        seen = set()
        count = 0
        for ns_id, url in self.sitemap_files():
            text = self.wiki.http.get(url).text
            locs = dict.fromkeys(RE_LOC.findall(text))  # 同一 URL 会因多语言变体重复出现
            logger.info("sitemap NS_%d：%d 条（去重后）", ns_id, len(locs))
            for loc in locs:
                title = self._title_from_loc(loc)
                if not title or title in seen:
                    continue
                lowered = title.lower()
                if any(lowered.startswith(prefix) for prefix in skip):
                    continue
                seen.add(title)
                count += 1
                yield title
                if limit and count >= limit:
                    return
        logger.info("sitemap 枚举结束：%d 个条目标题", count)


# ---------------------------------------------------------------------- #
# 2) 分类枚举
# ---------------------------------------------------------------------- #
class CategoryPage:
    __slots__ = ("name", "subcategories", "members", "next_pagefrom")

    def __init__(self, name, subcategories=None, members=None, next_pagefrom=None):
        self.name = name
        self.subcategories = subcategories or []
        self.members = members or []
        self.next_pagefrom = next_pagefrom


class CategoryWalker:
    def __init__(self, wiki, max_depth=1, max_categories=80, skip_prefixes=()):
        self.wiki = wiki
        self.max_depth = max(0, int(max_depth))
        self.max_categories = max(1, int(max_categories))
        self.namespaces = set(DEFAULT_NAMESPACES)
        for prefix in skip_prefixes or []:
            self.namespaces.add(prefix.rstrip(":").strip().lower())

    # ------------------------------------------------------------------ #
    # 单个分类页解析
    # ------------------------------------------------------------------ #
    def parse_category(self, html, name=""):
        doc = parse_html(html)

        subcategories = []
        sub_root = doc.find(node_id="mw-subcategories")
        if sub_root is not None:
            for link in sub_root.find_all("a"):
                title = self._title_from_href(link.get("href", ""))
                if title and title.lower().startswith("category:"):
                    cat_name = title.split(":", 1)[1].strip()
                    if cat_name and cat_name not in subcategories:
                        subcategories.append(cat_name)

        members = []
        next_pagefrom = None
        pages_root = doc.find(node_id="mw-pages")
        if pages_root is not None:
            for link in pages_root.find_all("a"):
                href = link.get("href", "")
                query = urllib.parse.urlparse(href).query
                params = urllib.parse.parse_qs(query)
                if "pagefrom" in params:
                    next_pagefrom = params["pagefrom"][0]
                    continue
                title = self._title_from_href(href)
                if title and not title.lower().startswith("category:"):
                    members.append(title)

        return CategoryPage(name, subcategories, members, next_pagefrom)

    @staticmethod
    def _title_from_href(href):
        if not href or not href.startswith("/w/"):
            return None
        path = href.split("#", 1)[0].split("?", 1)[0]
        raw = path[len("/w/"):]
        title = urllib.parse.unquote(raw).replace("_", " ").strip()
        return title or None

    # ------------------------------------------------------------------ #
    # 过滤
    # ------------------------------------------------------------------ #
    def is_article_title(self, title):
        if not title or title.startswith(("#", "//")):
            return False
        if ":" in title:
            prefix = title.split(":", 1)[0].strip().lower()
            if prefix in self.namespaces:
                return False
        return True

    # ------------------------------------------------------------------ #
    # 枚举一个分类的条目（只取第一页，robots 禁止 pagefrom 翻页）
    # ------------------------------------------------------------------ #
    def iter_category_members(self, name, on_first_page=None):
        url = self.wiki.category_url(name)
        try:
            html = self.wiki.get_html(url)
        except Exception as exc:
            logger.warning("分类页抓取失败 %s：%s", name, exc)
            return

        page = self.parse_category(html, name)
        if on_first_page is not None:
            on_first_page(page)
        if page.next_pagefrom:
            logger.info("分类 %s 还有后续页面，但 robots 禁止 ?pagefrom= 翻页，只取前 %d 条",
                        name, len(page.members))

        seen = set()
        for title in page.members:
            if title in seen:
                continue
            seen.add(title)
            if not self.is_article_title(title):
                continue
            yield title

    # ------------------------------------------------------------------ #
    # BFS：种子分类 -> 子分类
    # ------------------------------------------------------------------ #
    def walk(self, seeds, max_pages=None):
        queue = [(str(name).strip(), 0) for name in seeds if str(name).strip()]
        visited_categories = set()
        yielded = set()
        count = 0

        while queue and len(visited_categories) < self.max_categories:
            name, depth = queue.pop(0)
            if name in visited_categories:
                continue
            visited_categories.add(name)

            subcategories = []

            def capture(page, _subs=subcategories):
                _subs.extend(page.subcategories)

            for title in self.iter_category_members(name, on_first_page=capture):
                if title in yielded:
                    continue
                yielded.add(title)
                count += 1
                yield title
                if max_pages and count >= max_pages:
                    return

            if depth < self.max_depth:
                for sub in subcategories:
                    if sub not in visited_categories:
                        queue.append((sub, depth + 1))

            logger.info("分类完成：%s（深度 %d，子分类 %d，累计条目 %d）",
                        name, depth, len(subcategories), count)

        logger.info("分类枚举结束：访问 %d 个分类，产出 %d 个条目",
                    len(visited_categories), count)


if __name__ == "__main__":
    import sys
    sys.path.insert(0, ".")
    from acquire.http import HttpClient
    from acquire.wiki import MinecraftWiki

    client = HttpClient("https://zh.minecraft.wiki", delay=1.0)
    wiki = MinecraftWiki(client)
    print(list(SitemapWalker(wiki).iter_titles(limit=5)))
    print(list(CategoryWalker(wiki, max_depth=0).walk(["方块"], max_pages=5)))
