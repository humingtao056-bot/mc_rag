"""把清洗后的长文本切成适合向量检索的 chunk。

纯标准库实现。设计要点：

1. **先按标题层级切段**：正文里的标题用 Markdown 的 ``## `` 表示（清洗阶段生成的），
   每段记录完整的标题路径（如 ``("生成", "自然生成")``），检索命中后可以还原文中位置。
2. **再在段内按行/句切分**：正文的一行通常就是一个段落、一个列表项或一行表格；
   连续表格行、连续列表项会先并成一个"块"，避免把表格拆散。
3. **超长块按句末标点二次切分**，仍超长才硬切。
4. **相邻 chunk 之间保留 ``overlap`` 个字符的重叠**，从上一块尾部按句子边界截取，
   避免关键句正好被切开丢掉上下文。
5. 段尾过短的 chunk 会并回上一块（除非会把上一块撑得过大）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Sequence

# 标题行：清洗阶段输出的 `## 行为`、`### 自然生成`
HEADING_RE = re.compile(r"^(#{1,6})\s+(\S.*?)\s*$")
LIST_ITEM_RE = re.compile(r"^\s{0,3}[-*]\s+\S")
TABLE_ROW_RE = re.compile(r"^\s*\|?\s*[^|]+\s\|\s")

# 句子结束符（中文优先，英文句点容易和版本号/命令冲突，不参与切句）
SENTENCE_END = "。！？!?…；;"

DEFAULT_MAX_CHARS = 700
DEFAULT_MIN_CHARS = 120
DEFAULT_OVERLAP = 80


@dataclass
class Chunk:
    """一个待落库的 chunk。"""

    heading_path: tuple[str, ...]
    text: str
    kinds: list[str] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        return len(self.text)


def _is_table_row(line: str) -> bool:
    return bool(TABLE_ROW_RE.match(line))


def _is_list_item(line: str) -> bool:
    return bool(LIST_ITEM_RE.match(line))


def _line_kind(line: str) -> str:
    if _is_table_row(line):
        return "table"
    if _is_list_item(line):
        return "list"
    return "para"


def _split_long_text(text: str, limit: int) -> list[str]:
    """把超长文本按句末标点切成多段，单句仍超长则硬切。"""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        window = rest[:limit]
        cut = max(window.rfind(ch) for ch in SENTENCE_END)
        if cut < limit // 2:
            # 句末太靠前，退化为按换行/空格切，再不行硬切
            cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut < limit // 2:
            cut = limit - 1
        parts.append(rest[: cut + 1].rstrip())
        rest = rest[cut + 1 :].lstrip()
    if rest:
        parts.append(rest)
    return [p for p in parts if p]


def _build_pieces(lines: Sequence[str], limit: int) -> list[tuple[str, str]]:
    """把一段正文的行合并成"块"：连续表格行、连续列表项各并成一块。"""
    pieces: list[tuple[str, str]] = []
    buf: list[str] = []
    buf_kind = None

    def flush() -> None:
        nonlocal buf, buf_kind
        if buf:
            pieces.append((buf_kind or "para", "\n".join(buf)))
            buf = []
            buf_kind = None

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            flush()
            continue
        kind = _line_kind(line)
        if kind == "para":
            flush()
            pieces.append(("para", line.strip()))
            continue
        # 表格/列表：同类型连续行合并，且整体不超过 limit
        current_len = sum(len(x) + 1 for x in buf)
        if buf and (kind != buf_kind or current_len + len(line) > limit):
            flush()
        buf.append(line)
        buf_kind = kind
    flush()
    return pieces


def _tail_overlap(text: str, overlap: int) -> str:
    """取上一块尾部作为重叠上下文，尽量从句子边界开始。"""
    if overlap <= 0 or not text:
        return ""
    tail = text[-overlap:]
    # 找到第一个句末标点，从它后面开始，避免重叠段以半句话开头
    for i, ch in enumerate(tail):
        if ch in SENTENCE_END and i + 1 < len(tail) - 8:
            return tail[i + 1 :].strip()
    return tail.strip()


def split_section(
    lines: Sequence[str],
    max_chars: int = DEFAULT_MAX_CHARS,
    min_chars: int = DEFAULT_MIN_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> list[str]:
    """切分一个标题段落的正文行。"""
    pieces = _build_pieces(lines, max_chars)
    # 把超长块先拆开，保证原子块都 <= max_chars
    atoms: list[str] = []
    for _kind, text in pieces:
        atoms.extend(_split_long_text(text, max_chars))

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if current:
            chunks.append(_dedupe_lines("\n".join(current).strip()))
            current = []
            current_len = 0

    for atom in atoms:
        atom_len = len(atom)
        if current and current_len + 1 + atom_len > max_chars:
            flush()
            prefix = _tail_overlap(chunks[-1], overlap) if chunks else ""
            if prefix and len(prefix) + 1 + atom_len <= max_chars:
                current = [prefix]
                current_len = len(prefix)
        current.append(atom)
        current_len += atom_len + (1 if current_len else 0)
    flush()

    # 最后一块太短就并回上一块（合并后允许略微超长）
    if len(chunks) >= 2 and len(chunks[-1]) < min_chars:
        merged = chunks[-2] + "\n" + chunks[-1]
        if len(merged) <= max_chars * 1.25:
            chunks[-1] = merged
            chunks.pop(-2)
    return [c for c in chunks if c.strip()]


def iter_chunks(
    text: str,
    max_chars: int = DEFAULT_MAX_CHARS,
    min_chars: int = DEFAULT_MIN_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> Iterator[Chunk]:
    """按标题层级切分整篇正文，逐个产出 ``Chunk``。"""
    stack: list[tuple[int, str]] = []
    section_path: tuple[str, ...] = ()
    section_lines: list[str] = []

    def emit() -> Iterator[Chunk]:
        if not section_lines:
            return
        if not any(line.strip() for line in section_lines):
            # 只有标题没有正文的段落，仍然产出一个标题块，便于"这一节讲什么"类查询
            body = "\n".join(section_lines).strip()
            if body:
                yield Chunk(heading_path=section_path, text=body)
            return
        for piece in split_section(section_lines, max_chars, min_chars, overlap):
            yield Chunk(heading_path=section_path, text=piece)

    for raw in text.split("\n"):
        match = HEADING_RE.match(raw.strip())
        if not match:
            section_lines.append(raw)
            continue
        # 遇到新标题：先把上一段吐出去
        yield from emit()
        section_lines = []
        level = len(match.group(1))
        title = match.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        section_path = tuple(t for _lvl, t in stack)
        # 标题本身也作为正文首行，保证 chunk 里能看到小节名
        section_lines.append(title)
    yield from emit()


def _dedupe_lines(text: str) -> str:
    """去掉相邻的完全重复行（MC百科的标题常被同时输出成标题和正文首行）。"""
    lines = text.split("\n")
    out: list[str] = []
    last_nonempty = ""
    for line in lines:
        stripped = line.strip()
        if stripped and stripped == last_nonempty:
            continue
        out.append(line)
        if stripped:
            last_nonempty = stripped
    return "\n".join(out)


def _common_prefix(a: Sequence[str], b: Sequence[str]) -> tuple[str, ...]:
    result: list[str] = []
    for left, right in zip(a, b):
        if left != right:
            break
        result.append(left)
    return tuple(result)


def _is_heading_only(chunk: Chunk) -> bool:
    """整块只有标题行（没有正文），这种块没有检索价值，直接丢掉。"""
    lines = [line for line in chunk.text.split("\n") if line.strip()]
    return len(lines) <= 1


def merge_short(
    chunks: Sequence[Chunk],
    max_chars: int = DEFAULT_MAX_CHARS,
    min_chars: int = DEFAULT_MIN_CHARS,
) -> list[Chunk]:
    """把过短的块并入相邻块，减少碎片。

    只在两块标题路径存在公共前缀时才合并（至少同属一个上级小节），
    合并后路径取公共前缀，文本按顺序拼接。
    """
    merged: list[Chunk] = []
    for chunk in chunks:
        if _is_heading_only(chunk):
            continue
        if merged:
            prev = merged[-1]
            prefix = _common_prefix(prev.heading_path, chunk.heading_path)
            combined_len = len(prev.text) + 1 + len(chunk.text)
            if len(prev.text) < min_chars and combined_len <= max_chars * 1.1:
                path = prefix or prev.heading_path or chunk.heading_path
                merged[-1] = Chunk(
                    heading_path=path,
                    text=_dedupe_lines(prev.text + "\n" + chunk.text),
                )
                continue
        merged.append(chunk)
    return merged


def split_text(
    text: str,
    max_chars: int = DEFAULT_MAX_CHARS,
    min_chars: int = DEFAULT_MIN_CHARS,
    overlap: int = DEFAULT_OVERLAP,
    merge: bool = True,
) -> list[Chunk]:
    chunks = list(iter_chunks(text, max_chars, min_chars, overlap))
    if merge:
        chunks = merge_short(chunks, max_chars, min_chars)
    return chunks
