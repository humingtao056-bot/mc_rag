"""主界面那块浮窗的内容：现在是"农历 + 宜忌"，以后可以改成公告 / 广告。

配置存 `data/notice.json`，改它不用动代码：

```json
{"mode": "almanac", "title": "", "text": "", "link": "", "link_text": "查看详情"}
```

- `mode=almanac`：显示今天的农历、干支、值神、宜忌
- `mode=text`：显示 `title` + `text`，可选 `link`（公告、活动、广告都行）
- `mode=off`：整块不显示

审核员能在页面上直接改（`POST /api/admin/notice`），也支持手改文件后刷新。
"""

from __future__ import annotations

import json
import os
import time

from . import almanac
from . import config

PATH = os.path.join(config.DATA_DIR, "notice.json")
MODES = ("almanac", "text", "off")

DEFAULTS = {
    "mode": "almanac",
    "title": "",
    "text": "",
    "link": "",
    "link_text": "",
    "updated_at": 0,
}


class NoticeError(ValueError):
    pass


def load() -> dict:
    if not os.path.exists(PATH):
        return dict(DEFAULTS)
    try:
        with open(PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return dict(DEFAULTS)
    merged = dict(DEFAULTS)
    merged.update({k: v for k, v in data.items() if k in DEFAULTS})
    if merged["mode"] not in MODES:
        merged["mode"] = "almanac"
    return merged


def save(payload: dict) -> dict:
    mode = str(payload.get("mode") or "almanac").strip().lower()
    if mode not in MODES:
        raise NoticeError(f"mode 只能是 {'/'.join(MODES)}")
    text = str(payload.get("text") or "").strip()
    if len(text) > 2000:
        raise NoticeError("公告正文别超过 2000 字")
    data = {
        "mode": mode,
        "title": str(payload.get("title") or "").strip()[:80],
        "text": text,
        "link": str(payload.get("link") or "").strip()[:400],
        "link_text": str(payload.get("link_text") or "").strip()[:40],
        "updated_at": time.time(),
    }
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, PATH)
    return data


def payload() -> dict:
    """给前端的一整块（农历只在该模式下才算）。"""
    data = load()
    out = {
        "mode": data["mode"],
        "title": data["title"],
        "text": data["text"],
        "link": data["link"],
        "link_text": data["link_text"],
        "updated_at": data["updated_at"],
        "almanac": None,
    }
    if data["mode"] == "almanac":
        try:
            out["almanac"] = almanac.today()
        except Exception as exc:  # noqa: BLE001 - 农历算不出来不该拖垮页面
            out["almanac"] = {"available": False, "note": str(exc)[:80]}
    return out
