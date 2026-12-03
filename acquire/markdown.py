"""
    Markdown 清洗：acquire/markdown.py

    Modrinth 的项目介绍是 Markdown（可能夹着 HTML）。这里只做"去格式、留文字"：
      - 图片、徽章、链接地址全部丢掉，链接文字保留；
      - 裸 HTML 标签去掉，<br> 变换行；
      - 标题（#）保留，因为后续切分要靠它；
      - 代码块内容保留，缩进/围栏去掉。
"""
import re

RE_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
RE_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
RE_IFRAME = re.compile(r"<iframe\b[^>]*>.*?</iframe>", re.I | re.S)
RE_HTML_TAG = re.compile(r"</?[a-zA-Z][^>]{0,2000}>")
RE_BR = re.compile(r"<br\s*/?>", re.I)
RE_BADGE_LINE = re.compile(r"^\s*\[!\[.*$")
RE_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
RE_EMPTY_MARK = re.compile(r"^(#{1,6}|[-*_]{1,3})$")
RE_HR = re.compile(r"^\s*([-*_])\s*\1\s*\1[\s\-*_]*$")
# Markdown 表格：分隔行（|---|---|）只有竖线、冒号、短横
RE_TABLE_SEP = re.compile(r"^\|?[\s:|-]*-[\s:|-]*\|?$")


def _table_row(line):
    """把 `| a | b |` 归一成 `a | b`；全空行返回空串。"""
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    cells = [cell for cell in cells if cell]
    return " | ".join(cells)


def clean_markdown(text):
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = RE_BR.sub("\n", text)
    text = RE_IMAGE.sub("", text)
    text = RE_IFRAME.sub("", text)
    text = RE_LINK.sub(r"\1", text)
    text = RE_HTML_TAG.sub("", text)

    lines = []
    in_fence = False
    for raw in text.split("\n"):
        line = raw.rstrip()
        stripped = line.strip()

        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            if RE_BADGE_LINE.match(line) or RE_HR.match(line) or RE_EMPTY_MARK.match(stripped):
                continue
            if stripped.startswith("|"):
                if RE_TABLE_SEP.match(stripped):
                    continue
                row = _table_row(stripped)
                if not row:
                    continue
                lines.append(row)
                continue
            heading = RE_HEADING.match(stripped)
            if heading:
                lines.append(heading.group(1) + " " + heading.group(2).strip())
                continue
            if stripped.startswith(">"):
                stripped = stripped.lstrip("> ").strip()
            stripped = stripped.replace("**", "").replace("__", "").replace("`", "")
        else:
            stripped = line

        lines.append(stripped)

    # 折叠空行：连续空行只留一个
    out = []
    for line in lines:
        if line.strip():
            out.append(line.strip() if not line.startswith("    ") else line.rstrip())
        elif out and out[-1] != "":
            out.append("")
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def markdown_headings(text):
    return [match.group(2).strip() for match in (RE_HEADING.match(line) for line in text.split("\n")) if match]
