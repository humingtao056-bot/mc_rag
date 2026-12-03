"""
    抓取流水线：acquire/pipeline.py

    输入：标题序列（来自分类枚举或标题文件）
    输出：
        data/output/documents.jsonl   每行一个条目（DocumentRecord）
        data/output/failures.jsonl    失败记录
        data/output/_state.json       断点续爬状态
    流程：抓 HTML -> 清洗 -> 质量过滤 -> 落盘 -> 记录状态
"""
import json
import os
import time
import traceback

from acquire.http import FetchError
from acquire.models import DocumentRecord, FailureRecord, utc_now_iso
from base.logger import logger


class AcquirePipeline:
    def __init__(self, wiki, cleaner, out_dir, site="zh.minecraft.wiki", lang="zh",
                 min_char=80, resume=True, allow_namespaces=(0,),
                 doc_prefix="mcwiki", doc_type="wiki"):
        self.wiki = wiki
        self.cleaner = cleaner
        self.out_dir = out_dir
        self.site = site
        self.lang = lang
        self.min_char = int(min_char)
        self.resume = resume
        self.allow_namespaces = {int(ns) for ns in allow_namespaces}
        self.doc_prefix = doc_prefix.strip(":")
        self.doc_type = doc_type

        os.makedirs(out_dir, exist_ok=True)
        self.docs_path = os.path.join(out_dir, "documents.jsonl")
        self.fail_path = os.path.join(out_dir, "failures.jsonl")
        self.state_path = os.path.join(out_dir, "_state.json")

        self.state = self._load_state()
        self.seen_hashes = set(self.state.get("hashes", {}))

        self.stats = {
            "requested": 0, "written": 0, "skipped_done": 0, "skipped_short": 0,
            "skipped_dup": 0, "skipped_ns": 0, "failed": 0, "chars": 0,
        }

    # ------------------------------------------------------------------ #
    # 状态
    # ------------------------------------------------------------------ #
    def _load_state(self):
        if not (self.resume and os.path.exists(self.state_path)):
            return {"version": 1, "done": {}, "hashes": {}, "updated_at": None}
        try:
            with open(self.state_path, encoding="utf-8") as f:
                state = json.load(f)
            state.setdefault("done", {})
            state.setdefault("hashes", {})
            logger.info("断点续爬：已有 %d 条完成记录", len(state["done"]))
            return state
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("状态文件损坏，重新开始：%s", exc)
            return {"version": 1, "done": {}, "hashes": {}, "updated_at": None}

    def _save_state(self):
        self.state["updated_at"] = utc_now_iso()
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.state_path)

    def is_done(self, title):
        return self.resume and title in self.state["done"]

    # ------------------------------------------------------------------ #
    # 落盘
    # ------------------------------------------------------------------ #
    def _append_jsonl(self, path, payload):
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def _record_failure(self, title, url, error):
        self._append_jsonl(self.fail_path, FailureRecord(title=title, url=url, error=error).to_dict())
        self.stats["failed"] += 1

    # ------------------------------------------------------------------ #
    # 主流程
    # ------------------------------------------------------------------ #
    def run(self, titles, limit=None):
        start = time.time()
        for index, title in enumerate(titles, 1):
            if limit and self.stats["written"] >= limit:
                logger.info("达到 limit=%d，停止", limit)
                break
            self.stats["requested"] += 1
            title = str(title).strip().lstrip("\ufeff")
            if not title:
                continue
            if self.is_done(title):
                self.stats["skipped_done"] += 1
                continue

            try:
                self._process_one(title, index)
            except KeyboardInterrupt:
                logger.info("收到中断，保存状态后退出")
                self._save_state()
                raise
            except Exception as exc:  # 单条失败不影响整体
                self._save_state()
                if getattr(exc, "fatal", False):
                    # 被封这类错误继续跑只会把剩下几千页全记成失败，还在继续敲门
                    logger.error("致命错误，中止抓取：%s", exc)
                    raise
                logger.error("处理失败 %s：%s", title, exc)
                logger.debug(traceback.format_exc())
                self._record_failure(title, self.wiki.page_url(title), repr(exc))

            if index % 10 == 0:
                self._save_state()
                logger.info("进度：已处理 %d，写入 %d，失败 %d",
                            index, self.stats["written"], self.stats["failed"])

        self._save_state()
        self.stats["elapsed"] = round(time.time() - start, 1)
        self._log_summary()
        return self.stats

    def _process_one(self, title, index):
        url = self.wiki.page_url(title)
        try:
            page = self.wiki.fetch(title)
        except FetchError as exc:
            if getattr(exc, "fatal", False):
                raise
            self._record_failure(title, url, str(exc))
            return

        if page.namespace not in (None,) and page.namespace not in self.allow_namespaces:
            self.stats["skipped_ns"] += 1
            logger.debug("跳过命名空间页面：%s（ns=%s）", title, page.namespace)
            return

        result = self.cleaner.clean(page.html, title=page.title, page=page)
        text = result["text"].strip()
        if len(text) < self.min_char:
            self.stats["skipped_short"] += 1
            logger.debug("正文过短，跳过：%s（%d 字）", page.title, len(text))
            return

        doc_key = getattr(page, "doc_key", page.title)
        record = DocumentRecord(
            doc_id=f"{self.doc_prefix}:{doc_key}",
            site=self.site,
            lang=self.lang,
            title=page.title,
            url=page.url or url,
            doc_type=getattr(page, "doc_type", self.doc_type),
            revision_id=page.revision_id,
            article_id=page.article_id,
            categories=page.categories,
            headings=result["headings"],
            text=text,
            table_count=result.get("table_count", 0),
        ).finalize()

        if record.content_sha256 in self.seen_hashes:
            self.stats["skipped_dup"] += 1
            logger.debug("正文重复，跳过：%s", page.title)
            return

        self._append_jsonl(self.docs_path, record.to_dict())
        self.seen_hashes.add(record.content_sha256)
        self.state["done"][title] = {
            "revid": page.revision_id,
            "chars": record.char_count,
            "hash": record.content_sha256,
        }
        self.state["hashes"][record.content_sha256] = page.title
        self.stats["written"] += 1
        self.stats["chars"] += record.char_count
        logger.info("[%d] %s | %d 字 | %d 标题 | rev %s",
                    index, page.title, record.char_count,
                    len(record.headings), page.revision_id)

    def _log_summary(self):
        s = self.stats
        logger.info("=" * 60)
        logger.info("抓取完成：请求 %d，写入 %d，失败 %d，跳过(已完成 %d / 过短 %d / 重复 %d / 命名空间 %d)",
                    s["requested"], s["written"], s["failed"],
                    s["skipped_done"], s["skipped_short"], s["skipped_dup"], s["skipped_ns"])
        logger.info("总字数 %d，耗时 %ss，输出 %s", s["chars"], s.get("elapsed"), self.docs_path)
        logger.info("=" * 60)
