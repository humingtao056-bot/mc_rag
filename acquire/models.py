"""
    数据模型：acquire/models.py

    一条 JSONL = 一个条目（一篇文档），不做切分。
    字段刻意保持扁平，后续切分阶段直接读 text + headings 即可。
"""
import hashlib
import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone


def utc_now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


@dataclass
class DocumentRecord:
    doc_id: str
    site: str
    lang: str
    title: str
    url: str
    doc_type: str = ""
    revision_id: int = None
    article_id: int = None
    categories: list = field(default_factory=list)
    headings: list = field(default_factory=list)
    text: str = ""
    char_count: int = 0
    table_count: int = 0
    fetched_at: str = ""
    content_sha256: str = ""

    def finalize(self):
        """补全派生字段，返回自身。"""
        self.char_count = len(self.text)
        self.content_sha256 = hashlib.sha256(self.text.encode("utf-8")).hexdigest()
        if not self.fetched_at:
            self.fetched_at = utc_now_iso()
        return self

    def to_dict(self):
        return asdict(self)

    def to_json(self):
        return json.dumps(self.to_dict(), ensure_ascii=False)


@dataclass
class FailureRecord:
    title: str
    url: str
    error: str
    time: str = ""

    def to_dict(self):
        data = asdict(self)
        if not data["time"]:
            data["time"] = utc_now_iso()
        return data
