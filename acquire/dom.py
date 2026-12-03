"""
    极简 DOM：acquire/dom.py

    运行环境装不了 bs4/lxml（沙箱里 pip 写不了临时文件），所以用标准库 html.parser
    自建一棵轻量 DOM，只提供清洗正文需要的几个能力：
        - classes / id / get
        - find / find_all（按 tag、class、id 过滤）
        - text_content
    不追求 HTML5 容错规范，够处理 MediaWiki 输出即可。
"""
from html.parser import HTMLParser

# 空元素：不需要闭合标签
VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

# 这些标签在清洗时通常连同子树一起丢弃
INLINE_IGNORE = frozenset({"script", "style", "img", "svg", "audio", "video", "iframe", "noscript"})


class Node:
    """DOM 节点。tag 为 "#text" 时表示文本节点，内容在 text 里。"""

    __slots__ = ("tag", "attrs", "children", "parent", "text")

    def __init__(self, tag, attrs=None, parent=None, text=""):
        self.tag = tag
        self.attrs = dict(attrs or {})
        self.children = []
        self.parent = parent
        self.text = text

    # ---------- 属性 ----------
    @property
    def classes(self):
        return set((self.attrs.get("class") or "").split())

    @property
    def id(self):
        return self.attrs.get("id") or ""

    def get(self, key, default=None):
        return self.attrs.get(key, default)

    def append(self, child):
        child.parent = self
        self.children.append(child)

    # ---------- 遍历 ----------
    def element_children(self):
        return [c for c in self.children if c.tag != "#text"]

    def iter(self):
        """深度优先遍历所有后代（不含自身）。"""
        yield self
        for child in self.children:
            if child.tag == "#text":
                continue
            yield from child.iter()

    def text_content(self):
        parts = []
        stack = [self]
        while stack:
            node = stack.pop()
            if node.tag == "#text":
                parts.append(node.text)
            elif node.tag == "br":
                parts.append("\n")
            else:
                stack.extend(reversed(node.children))
        return "".join(parts)

    # ---------- 查找 ----------
    def _match(self, tag=None, cls=None, node_id=None, pred=None):
        if tag is not None:
            tags = (tag,) if isinstance(tag, str) else tuple(tag)
            if self.tag not in tags:
                return False
        if cls is not None:
            if cls not in self.classes:
                return False
        if node_id is not None and self.id != node_id:
            return False
        if pred is not None and not pred(self):
            return False
        return True

    def find(self, tag=None, cls=None, node_id=None, pred=None):
        for node in self.iter():
            if node is self:
                continue
            if node._match(tag, cls, node_id, pred):
                return node
        return None

    def find_all(self, tag=None, cls=None, node_id=None, pred=None, limit=None):
        found = []
        for node in self.iter():
            if node is self:
                continue
            if node._match(tag, cls, node_id, pred):
                found.append(node)
                if limit and len(found) >= limit:
                    break
        return found

    def __repr__(self):
        if self.tag == "#text":
            return f"<#text {self.text[:20]!r}>"
        return f"<{self.tag} class={self.attrs.get('class', '')!r} id={self.id!r}>"


class _TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, parent=self.stack[-1])
        self.stack[-1].append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, parent=self.stack[-1])
        self.stack[-1].append(node)

    def handle_endtag(self, tag):
        # 向上找最近的同名标签，找不到就忽略（容错）
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if not data:
            return
        parent = self.stack[-1]
        if parent.children and parent.children[-1].tag == "#text":
            parent.children[-1].text += data
        else:
            parent.append(Node("#text", parent=parent, text=data))


def parse_html(html):
    """把 HTML 字符串解析成 DOM，返回根节点。"""
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


if __name__ == "__main__":
    doc = parse_html('<div id="a" class="x y">hi <b>bold</b><br>tail</div>')
    div = doc.find(node_id="a")
    print(div, div.classes, repr(div.text_content()))
