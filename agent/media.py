"""附件落盘与文本抽取：图片 / PDF / docx / md / txt。

设计取舍：

- **文件本体在磁盘**（`data/media/<sha1 前 16 位>.<ext>`），库里只存元数据与抽取出的文本。
  把几 MB 的图片塞进 MySQL 会让备份和查询都变慢，论坛这种量级没必要。
- **文本抽取在入库时做一次**：审核 agent 和后续检索都直接读 `extract_text`，不用每次重解析。
- 图片尺寸自己解析（PNG/JPEG/GIF/WebP 的头部），不引 Pillow——只为了取宽高不值一个依赖。
- PDF 用 pypdf（可选依赖），没装就把文件当纯附件，不阻塞发帖。
"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MEDIA_DIR = PROJECT_ROOT / "data" / "media"

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_DOC_BYTES = 12 * 1024 * 1024

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
DOC_EXTS = {".pdf", ".docx", ".md", ".txt", ".log", ".json"}

MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".log": "text/plain",
    ".json": "application/json",
}


class MediaError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "bad_media"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def kind_for(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in DOC_EXTS:
        return "document"
    raise MediaError(f"不支持的文件类型 {ext or '(无扩展名)'}；允许：{'、'.join(sorted(IMAGE_EXTS | DOC_EXTS))}")


def _image_size(data: bytes) -> tuple[int, int]:
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            return int(w), int(h)
        if data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            return int(w), int(h)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if chunk == b"VP8X":
                w = int.from_bytes(data[24:27], "little") + 1
                h = int.from_bytes(data[27:30], "little") + 1
                return w, h
            if chunk == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                return int(w & 0x3FFF), int(h & 0x3FFF)
        if data[:2] == b"\xff\xd8":
            idx = 2
            while idx + 9 < len(data):
                if data[idx] != 0xFF:
                    idx += 1
                    continue
                marker = data[idx + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", data[idx + 5: idx + 9])
                    return int(w), int(h)
                seg_len = struct.unpack(">H", data[idx + 2: idx + 4])[0]
                idx += 2 + seg_len
    except Exception:  # noqa: BLE001 - 尺寸拿不到就不显示，不影响发帖
        pass
    return 0, 0


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def extract_docx_text(data: bytes, limit: int = 200000) -> str:
    """docx 就是 zip + XML：把 w:t 里的文字抠出来，段落之间换行。"""
    try:
        import io

        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - 损坏的 docx 就当无文本
        return ""
    parts: list[str] = []
    for para in re.split(r"</w:p>", xml):
        texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, re.S)
        if texts:
            line = "".join(texts)
            line = re.sub(r"<[^>]+>", "", line)
            parts.append(line.strip())
    text = "\n".join(line for line in parts if line)
    return text[:limit]


def extract_pdf_text(data: bytes, limit: int = 200000) -> str:
    try:
        from pypdf import PdfReader  # 可选依赖
    except Exception:  # noqa: BLE001
        return ""
    try:
        import io

        reader = PdfReader(io.BytesIO(data))
        chunks: list[str] = []
        for page in reader.pages[:40]:
            chunks.append(page.extract_text() or "")
            if sum(len(c) for c in chunks) > limit:
                break
        return "\n".join(chunks)[:limit]
    except Exception:  # noqa: BLE001 - 加密/损坏的 PDF 不阻塞发帖
        return ""


def extract_text(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext in (".txt", ".md", ".log", ".json"):
        return _decode_text(data)[:200000]
    if ext == ".docx":
        return extract_docx_text(data)
    if ext == ".pdf":
        return extract_pdf_text(data)
    return ""


def save(filename: str, data: bytes, owner_id: int, mime: str = "") -> dict:
    """落盘 + 抽文本，返回要写进 forum_media 的字段。"""
    if not data:
        raise MediaError("文件是空的")
    kind = kind_for(filename)
    limit = MAX_IMAGE_BYTES if kind == "image" else MAX_DOC_BYTES
    if len(data) > limit:
        raise MediaError(f"文件太大（{len(data) / 1048576:.1f} MB），上限 {limit // 1048576} MB", 413, "too_large")

    ext = Path(filename).suffix.lower()
    digest = hashlib.sha256(data).hexdigest()
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    stored = MEDIA_DIR / f"{digest[:16]}{ext}"
    if not stored.exists():
        stored.write_bytes(data)

    width = height = 0
    if kind == "image":
        width, height = _image_size(data)

    return {
        "kind": kind,
        "filename": Path(filename).name,
        "mime": mime or MIME_BY_EXT.get(ext, "application/octet-stream"),
        "path": str(stored.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        "sha256": digest,
        "width": width,
        "height": height,
        "extract_text": extract_text(filename, data),
    }


def read(rel_path: str) -> bytes:
    path = (PROJECT_ROOT / rel_path).resolve()
    if PROJECT_ROOT not in path.parents or not path.exists():
        raise MediaError("附件不存在", 404, "no_file")
    return path.read_bytes()


def guess_mime(path: str) -> str:
    return MIME_BY_EXT.get(os.path.splitext(path)[1].lower(), "application/octet-stream")
