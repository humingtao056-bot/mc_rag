"""
    正文清洗：acquire/html_cleaner.py

    目标：把 MediaWiki 条目页的 HTML 洗成"能直接喂给 RAG"的纯文本。
    保留：正文段落、标题层级、列表、定义列表、表格文本、图注、版本适用说明。
    丢弃：目录、编辑链接、导航框、引用角标与参考文献、分类栏、页脚、合成表等。

    输出的 text 里标题用 Markdown 的 # 标记，后续切分/检索可以直接按标题切。
"""
import re

from acquire.dom import parse_html

HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})

# 块级标签：渲染时每个都会独占一行
BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "center", "details", "dialog",
    "dd", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer",
    "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main",
    "ol", "p", "pre", "section", "summary", "table", "tbody", "td", "tfoot",
    "th", "thead", "tr", "ul",
})

INLINE_IGNORE = frozenset({"script", "style", "img", "svg", "audio", "video", "iframe", "noscript"})

WS_RE = re.compile(r"[ \t\r\f\v\u00a0]+")
HEADING_LINE_RE = re.compile(r"^(#{1,6}) ")
NOISE_LINE_RE = re.compile(r"^[↑\^\s]*$|^\[?\s*编辑(\s*\|.*)?\]?$")


def normalize_inline(text):
    """压缩行内空白，保留换行。"""
    text = WS_RE.sub(" ", text)
    out = []
    for line in text.split("\n"):
        line = line.strip()
        if line:
            out.append(line)
    return "\n".join(out)


class HtmlCleaner:
    def __init__(self, drop_tags=(), drop_classes=(), drop_ids=(), drop_table_classes=()):
        self.drop_tags = {tag.lower() for tag in drop_tags}
        self.drop_classes = set(drop_classes)
        self.drop_ids = set(drop_ids)
        self.drop_table_classes = list(drop_table_classes)

        self.lines = []
        self.headings = []

    # ------------------------------------------------------------------ #
    # 对外入口
    # ------------------------------------------------------------------ #
    def clean(self, html, title=None, page=None):
        """返回 {"text": str, "headings": [str], "table_count": int}。

        page 是可选的原页面对象，子类（如 MC百科的清洗器）需要靠它区分页面类型；
        基类不使用，只为保持统一签名。
        """
        doc = parse_html(html)
        root = self._select_root(doc, page)
        if root is None:
            return {"text": "", "headings": [], "table_count": 0}
        return self._clean_root(root)

    def _clean_root(self, root):
        self.lines = []
        self.headings = []
        self._prune(root)

        table_count = len(root.find_all("table"))
        self._render_children(root)
        text = self._postprocess(self.lines)
        # 以最终文本为准重建标题列表：空栏目会被后处理删掉，避免 headings 与 text 不一致
        headings = [HEADING_LINE_RE.sub("", line) for line in text.split("\n")
                    if HEADING_LINE_RE.match(line)]
        return {"text": text, "headings": headings, "table_count": table_count}

    # ------------------------------------------------------------------ #
    # 定位正文根节点
    # ------------------------------------------------------------------ #
    @staticmethod
    def _select_root(doc, page=None):
        content = doc.find(node_id="mw-content-text")
        if content is None:
            return None
        parser_output = content.find(cls="mw-parser-output")
        return parser_output if parser_output is not None else content

    # ------------------------------------------------------------------ #
    # 剪枝
    # ------------------------------------------------------------------ #
    def _should_drop(self, node):
        if node.tag in self.drop_tags:
            return True
        if node.tag == "style":
            return True
        classes = node.classes
        if classes & self.drop_classes:
            return True
        if node.id and node.id in self.drop_ids:
            return True
        if node.tag == "table" and self.drop_table_classes:
            joined = " ".join(classes)
            if any(frag in joined for frag in self.drop_table_classes):
                return True
        if node.tag == "sup" and "reference" in classes:
            return True
        return False

    def _prune(self, node):
        kept = []
        for child in node.children:
            if child.tag == "#text":
                kept.append(child)
                continue
            if self._should_drop(child):
                continue
            self._prune(child)
            kept.append(child)
        node.children = kept
        for child in kept:
            child.parent = node

    # ------------------------------------------------------------------ #
    # 渲染
    # ------------------------------------------------------------------ #
    def _emit(self, text):
        if text:
            self.lines.append(text)

    def _emit_heading(self, level, text):
        level = max(1, min(int(level or 2), 6))
        self.lines.append("#" * level + " " + text)
        self.headings.append(text)

    def _render_children(self, node):
        """渲染一个容器：连续的行内内容聚成一段，块级元素各自展开。"""
        buf = []

        def flush():
            if buf:
                text = normalize_inline("".join(buf))
                if text:
                    self.lines.append(text)
                buf.clear()

        for child in node.children:
            if child.tag == "#text":
                buf.append(child.text)
            elif child.tag == "br":
                buf.append("\n")
            elif child.tag in INLINE_IGNORE:
                continue
            elif child.tag in BLOCK_TAGS:
                flush()
                self._render_block(child)
            else:
                buf.append(self._inline(child))
        flush()

    def _render_block(self, node):
        tag = node.tag
        if tag in INLINE_IGNORE:
            return

        classes = node.classes
        # MediaWiki 1.39+ 的标题包了一层 div.mw-heading.mw-heading2
        if tag == "div" and "mw-heading" in classes:
            level = 2
            for cls in classes:
                if cls.startswith("mw-heading") and cls[len("mw-heading"):].isdigit():
                    level = int(cls[len("mw-heading"):])
            heading = node.find(pred=lambda n: n.tag in HEADING_TAGS)
            text = self._inline(heading if heading is not None else node)
            if text:
                self._emit_heading(level, text)
            return

        if tag in HEADING_TAGS:
            text = self._inline(node)
            if text:
                self._emit_heading(int(tag[1]), text)
            return

        if tag == "p":
            heading = self._heading_text(node)
            if heading is not None:
                self._emit_heading(heading[0], heading[1])
                return
            text = self._inline(node)
            if text:
                self.lines.append(text)
            return

        if tag in ("ul", "ol"):
            self._render_list(node, depth=0)
            return

        if tag == "dl":
            self._render_dl(node)
            return

        if tag == "table":
            self._render_table(node)
            return

        if tag == "pre":
            text = node.text_content().strip("\n")
            if text.strip():
                self.lines.append(text)
            return

        if tag == "figcaption":
            text = self._inline(node)
            if text:
                self.lines.append("图注：" + text)
            return

        if tag == "hr":
            return

        if tag in BLOCK_TAGS:
            self._render_children(node)
            return

        # 其他未知标签当作行内容器
        text = self._inline(node)
        if text:
            self.lines.append(text)

    def _heading_text(self, node):
        """子类可覆盖：把某个块级节点识别成标题，返回 (level, text)；不是标题返回 None。"""
        return None

    def _render_list(self, node, depth):
        indent = "  " * depth
        for li in node.element_children():
            if li.tag != "li":
                continue
            text = self._inline(li)  # 嵌套的 ul/ol 是块级，已被排除
            if text:
                self.lines.append(f"{indent}- {text}")
            for sub in li.element_children():
                if sub.tag in ("ul", "ol"):
                    self._render_list(sub, depth + 1)

    def _render_dl(self, node):
        for child in node.element_children():
            if child.tag == "dt":
                text = self._inline(child)
                if text:
                    self.lines.append(text)
            elif child.tag == "dd":
                text = self._inline(child)
                if text:
                    self.lines.append("  - " + text)
            elif child.tag in ("ul", "ol"):
                self._render_list(child, depth=1)

    def _render_table(self, node):
        rows = []

        def collect(n):
            for child in n.element_children():
                if child.tag == "table":  # 嵌套表格单独处理，避免重复
                    continue
                if child.tag == "tr":
                    rows.append(child)
                else:
                    collect(child)

        collect(node)
        for tr in rows:
            cells = []
            for cell in tr.element_children():
                if cell.tag in ("td", "th"):
                    cells.append(self._cell_text(cell))
            cells = [c for c in cells if c]
            if cells:
                self.lines.append(" | ".join(cells))

    def _cell_text(self, cell):
        text = self._inline(cell)
        if text:
            return text.replace("\n", " ").strip()
        parts = [self._inline(child) for child in cell.element_children()]
        return " ".join(p.replace("\n", " ") for p in parts if p).strip()

    def _inline(self, node):
        """拼接行内文本；块级子孙一律跳过（它们由块渲染器处理）。"""
        parts = []

        def rec(n):
            for child in n.children:
                if child.tag == "#text":
                    parts.append(child.text)
                elif child.tag == "br":
                    parts.append("\n")
                elif child.tag in INLINE_IGNORE:
                    continue
                elif child.tag in BLOCK_TAGS:
                    continue
                else:
                    rec(child)

        rec(node)
        return normalize_inline("".join(parts))

    # ------------------------------------------------------------------ #
    # 后处理
    # ------------------------------------------------------------------ #
    @staticmethod
    def _postprocess(lines):
        cleaned = []
        prev = None
        for raw in lines:
            if raw is None:
                continue
            line = raw.rstrip()
            if not line.strip():
                continue
            if not line.strip(" |"):  # 只剩竖线的空表格行（如模板生成的 Material rows）
                continue
            if NOISE_LINE_RE.match(line.strip()):
                continue
            if line == prev:  # 连续重复行（模板残留）去重
                continue
            # 去掉行尾悬挂的竖线（空单元格残留）
            line = re.sub(r"\s*\|\s*$", "", line)
            if not line.strip():
                continue
            cleaned.append(line)
            prev = line
        cleaned = HtmlCleaner._drop_empty_sections(cleaned)
        return "\n".join(cleaned)

    @staticmethod
    def _drop_empty_sections(lines):
        """删掉整棵子树都没有正文的标题（如"画廊""参考""导航"这些被剪掉的栏目）。"""
        is_heading = [bool(HEADING_LINE_RE.match(line)) for line in lines]
        levels = [
            len(HEADING_LINE_RE.match(line).group(1)) if is_heading[i] else 0
            for i, line in enumerate(lines)
        ]
        drop = set()
        total = len(lines)
        for i, line in enumerate(lines):
            if not is_heading[i]:
                continue
            level = levels[i]
            has_content = False
            j = i + 1
            while j < total:
                if is_heading[j] and levels[j] <= level:
                    break
                if not is_heading[j]:
                    has_content = True
                    break
                j += 1
            if not has_content:
                drop.add(i)
        return [line for i, line in enumerate(lines) if i not in drop]


def clean_article(html, title=None, **kwargs):
    """便捷函数：一次性清洗并返回 dict。"""
    return HtmlCleaner(**kwargs).clean(html, title=title)


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:  # 传入本地 HTML 文件
        with open(sys.argv[1], encoding="utf-8") as f:
            html = f.read()
    else:  # 没传文件就现抓一个条目
        from acquire.http import HttpClient
        from acquire.wiki import MinecraftWiki

        client = HttpClient("https://zh.minecraft.wiki", delay=1.0)
        html = MinecraftWiki(client).fetch("方块").html

    result = clean_article(html, drop_classes={"toc", "mw-editsection", "navbox", "reference",
                                               "mw-references-wrap", "catlinks", "printfooter",
                                               "hatnote", "gallery", "searchaux", "portal"},
                           drop_tags={"script", "style", "img", "svg"},
                           drop_table_classes=["crafting", "navbox"])
    print("headings:", result["headings"])
    print("chars:", len(result["text"]))
    print("----")
    print(result["text"][:2000])
