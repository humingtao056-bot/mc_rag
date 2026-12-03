"""
    MC百科抓取与清洗：acquire/mcmod.py

    MC百科（www.mcmod.cn）是中文 Minecraft 模组资料站，和 Minecraft Wiki 互补：
        /class/<id>.html     模组介绍      doc_type=mod
        /post/<id>.html      教程          doc_type=tutorial
        /modpack/<id>.html   整合包介绍    doc_type=modpack
        /item/<id>.html      物品/方块资料 doc_type=item

    与 wiki 的差别（清洗器要单独处理）：
      - 没有 MediaWiki 的 #mw-content-text，正文分散在几个 class 里，按页面类型取根；
      - 小节标题不是 <h2>，而是 <p><strong>标题</strong></p> 或很短的 <p>标题</p>；
      - 页面标题只能从 <title> 里拆（"工业时代2 (Industrial Craft 2) - MC百科|..."）。

    robots.txt 很宽松：只禁各种 /add、/edit 和 /modpack/version/ 等后台路径，
    资料页、教程页都允许抓，且声明了 sitemap。
"""
import re

from acquire.dom import parse_html
from acquire.http import FetchError
from acquire.html_cleaner import HtmlCleaner, normalize_inline

SITE = "www.mcmod.cn"
BASE_URL = "https://www.mcmod.cn"

KINDS = ("class", "item", "modpack", "post")
KIND_LABELS = {"class": "模组", "item": "物品", "modpack": "整合包", "post": "教程"}
KIND_DOC_TYPES = {"class": "mod", "item": "item", "modpack": "modpack", "post": "tutorial"}

RE_KEY = re.compile(r"^(class|item|modpack|post):(\d+)$")
RE_PAGE_URL = re.compile(r"/(class|item|modpack|post)/(\d+)\.html")
RE_SITE_SUFFIX = re.compile(r"\s*[-–—]\s*MC百科.*$")
RE_PARENT = re.compile(r"^\[[^\]]*\].*\(.+\)$")

# 这些块是广告、评论区、相关推荐、右侧资料栏，正文里一律不要
DROP_CLASSES = {
    "comment", "comment-ad", "comment-item", "text-area-post", "class-menu-page",
    "class-info", "class-text-top", "item-give", "item-dict", "item-aspect",
    "post-info", "post-side", "post-menu", "ad", "adsbygoogle", "hidden",
    "item-table-hover", "class-status", "class-source", "class-official-group",
}


class BannedError(FetchError):
    """IP 被 MC百科防火墙封禁——属于致命错误，应立刻停止整轮抓取。"""

    fatal = True


def _raise_if_banned(text, url=""):
    """MC百科触发防火墙时返回 200 + 一页封禁公告（约 373 字节）。

    这种响应清洗出来是 0 字，看起来和"页面太短"一模一样，
    必须显式识别，否则整轮抓取会 0 写入却报成功。
    """
    if "已被系统封禁" in text or "You have been banned" in text:
        raise BannedError(f"IP 已被 MC百科防火墙封禁（{url}），稍后再试或换出口 IP", 403, url)


def split_key(key):
    """"class:2" -> ("class", 2)；已经是 (kind, id) 则原样返回。"""
    if isinstance(key, tuple):
        return key[0], int(key[1])
    match = RE_KEY.match(str(key).strip())
    if not match:
        raise ValueError(f"无法识别的 MC百科页面标识：{key!r}（应为 class:2 这种形式）")
    return match.group(1), int(match.group(2))


def key_from_url(url):
    match = RE_PAGE_URL.search(url or "")
    if not match:
        raise ValueError(f"无法从 URL 识别 MC百科页面：{url!r}")
    return f"{match.group(1)}:{match.group(2)}"


class McmodPage:
    """一个 MC百科页面，字段和 WikiPage 对齐，便于复用同一条流水线。"""

    __slots__ = ("kind", "page_id", "doc_key", "doc_type", "title", "parent",
                 "url", "html", "categories", "revision_id", "article_id",
                 "namespace", "requested_key")

    def __init__(self, kind, page_id, title, url, html, categories=None,
                 parent=None, requested_key=None):
        self.kind = kind
        self.page_id = int(page_id)
        self.doc_key = f"{kind}:{self.page_id}"
        self.doc_type = KIND_DOC_TYPES.get(kind, kind)
        self.title = title
        self.parent = parent
        self.url = url
        self.html = html
        self.categories = list(categories or [])
        self.revision_id = None
        self.article_id = self.page_id
        self.namespace = None  # 没有命名空间概念，交给流水线时视为"总是允许"
        self.requested_key = requested_key or self.doc_key

    def __repr__(self):
        return f"<McmodPage {self.doc_key} {self.title!r} {len(self.html)}B>"


class McmodSite:
    """MC百科的抓取入口，接口与 acquire.wiki.MinecraftWiki 保持一致。"""

    def __init__(self, http_client, base_url=BASE_URL):
        self.http = http_client
        self.base_url = (base_url or BASE_URL).rstrip("/")

    def page_url(self, key):
        kind, page_id = split_key(key)
        return f"{self.base_url}/{kind}/{page_id}.html"

    def fetch(self, key):
        url = self.page_url(key)
        response = self.http.get(url)
        # 触发防火墙后站点会返回 200 + 一页 373 字节的封禁公告，
        # 清洗出来是 0 字，看起来像"页面太短"，很容易被当成正常结果吞掉。
        _raise_if_banned(response.text, url)
        return self.parse(key, response.text, response.url or url)

    def get_html(self, url):
        text = self.http.get(url).text
        _raise_if_banned(text, url)
        return text

    @classmethod
    def parse(cls, key, html, final_url=None):
        kind, page_id = split_key(key)
        doc = parse_html(html)
        title, parent = cls._parse_title(doc, kind)
        categories = cls._parse_categories(doc, kind, parent)
        return McmodPage(
            kind=kind,
            page_id=page_id,
            title=title or f"{KIND_LABELS.get(kind, kind)} {page_id}",
            url=final_url or f"{BASE_URL}/{kind}/{page_id}.html",
            html=html,
            categories=categories,
            parent=parent,
            requested_key=f"{kind}:{page_id}",
        )

    # ------------------------------------------------------------------ #
    # 元数据
    # ------------------------------------------------------------------ #
    @staticmethod
    def _parse_title(doc, kind):
        node = doc.find("title")
        raw = normalize_inline(node.text_content()) if node is not None else ""
        raw = RE_SITE_SUFFIX.sub("", raw).strip()
        parent = None
        # 教程/物品的标题形如 "基础红石电路教程 - [MC]我的世界原版 (Minecraft)"，
        # 后面这段是所属模组，留作标签。模组页自己的标题也带括号，所以只对这两类拆。
        if kind in ("post", "item"):
            head, sep, tail = raw.rpartition(" - ")
            if sep and RE_PARENT.match(tail.strip()):
                raw, parent = head.strip(), tail.strip()
        return raw, parent

    @staticmethod
    def _parse_categories(doc, kind, parent=None):
        tags = []
        if parent:
            tags.append(parent)

        # 分类标签在 .common-class-category > ul > li > a 里（不带分隔符，只能逐个 <a> 取）
        for node in doc.find_all(cls="common-class-category"):
            for anchor in node.find_all("a"):
                text = normalize_inline(anchor.text_content())
                if text:
                    tags.append(text)

        # .class-info-left 里每个 <li> 是一个字段："模组标签: ..." / "整合包类型: ..."
        for node in doc.find_all(cls="class-info-left"):
            for label, values in _field_values(node, ("模组标签", "整合包类型", "整合包标签")).items():
                if label == "模组标签":
                    tags.extend(values)  # 模组标签本身就是标签，不必带字段名
                else:
                    tags.append(f"{label}: {'、'.join(values)}")

        if kind == "item":
            for node in doc.find_all(cls="item-info-table"):
                fields = _field_values(node, ("资料分类",))
                if "资料分类" in fields:
                    tags.extend(fields["资料分类"])
                    break

        # 去重但保持顺序
        return list(dict.fromkeys(tag.strip() for tag in tags if tag and tag.strip()))


def _field_values(container, labels):
    """从 "模组标签: ..." 这类字段块里取指定标签的值。

    字段块有两种形态：`.class-info-left` 里每个 <li> 一个字段（值可能是多个 <a>，即多个标签）；
    `.item-info-table` 里是表格，整块文本拼在一起。返回 {标签: [值, ...]}。
    """
    rows = []
    items = container.find_all("li") or container.find_all("tr")
    if items:
        for item in items:
            text = normalize_inline(item.text_content())
            anchors = [normalize_inline(a.text_content()) for a in item.find_all("a")]
            anchors = [anchor for anchor in anchors if anchor]
            rows.append((text, anchors))
    else:
        rows.append((normalize_inline(container.text_content()), []))

    wanted = {}
    for text, anchors in rows:
        for label in labels:
            if label in wanted:
                continue
            match = re.match(rf"^{label}\s*[:：]\s*(.+)$", text)
            if not match:
                continue
            if anchors:
                wanted[label] = anchors
                continue
            value = match.group(1).strip()
            # 值里可能粘着下一个字段，按任意标签前缀切掉
            value = re.split(r"(?:支持平台|运作方式|运行环境|收录时间|编辑次数|最后编辑|"
                             r"最后推荐|模组标签|整合包类型|打包方式|整合包标签|相关链接|"
                             r"资料分类|最大堆叠|采集工具)\s*[:：]", value)[0].strip()
            if value:
                wanted[label] = [value]
    return wanted


class McmodCleaner(HtmlCleaner):
    """MC百科正文清洗：按页面类型选根，再把 <p><strong>标题</strong></p> 还原成小节。"""

    def __init__(self, drop_tags=("script", "style", "iframe", "noscript", "button", "input"),
                 drop_classes=None, drop_ids=(), drop_table_classes=()):
        super().__init__(
            drop_tags=set(drop_tags),
            drop_classes=DROP_CLASSES if drop_classes is None else set(drop_classes),
            drop_ids=set(drop_ids),
            drop_table_classes=drop_table_classes,
        )

    # ------------------------------------------------------------------ #
    # 选根
    # ------------------------------------------------------------------ #
    def _select_root(self, doc, page=None):
        kind = getattr(page, "kind", None) or "class"
        if kind == "post":
            return self._root_post(doc)
        if kind == "item":
            return (doc.find(cls="item-content")
                    or self._first_common_text(doc)
                    or doc.find(cls="maintext"))
        if kind == "modpack":
            return (self._first_common_text(doc)
                    or doc.find(cls="class-text"))
        return self._root_mod(doc)

    @staticmethod
    def _root_mod(doc):
        """模组页有两个 .class-menu-main：第一个是"物品/方块(615条)"索引，第二个才是正文。"""
        for menu in doc.find_all(cls="class-menu-main"):
            body = menu.find(cls="common-text")
            if body is not None:
                return body
        return doc.find(cls="class-text")

    @staticmethod
    def _root_post(doc):
        content = doc.find(cls="post-content")
        if content is None:
            return doc.find(cls="common-text")
        text = content.find(cls="text")
        return text if text is not None else content

    @staticmethod
    def _first_common_text(doc):
        for node in doc.find_all(cls="common-text"):
            if "item-content" in node.classes:
                continue
            return node
        return None

    # ------------------------------------------------------------------ #
    # 伪标题
    # ------------------------------------------------------------------ #
    def _heading_text(self, node):
        text = self._inline(node)
        if not text or len(text) > 30:
            return None
        # 句子不像小节标题：有句读、或结尾是标点/括号，直接当正文
        if re.search(r"[。！？；，、：:]", text) or text[-1] in "）)】」":
            return None
        if node.find("a") is not None or node.find("img") is not None:
            return None
        if node.find("strong") is not None or node.find("b") is not None:
            return (2, text)
        # 纯文本的短行（"简介"、"注意事项"、"相关消息"）也算小节，但不能是数字/参数
        if 2 <= len(text) <= 16 and not re.search(r"\d", text):
            return (2, text)
        return None
