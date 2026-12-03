"""
    重建断点状态：scripts/rebuild_state.py

    `_state.json` 是每 10 条落盘一次，如果进程被强杀、或者手工去重过 documents.jsonl，
    状态就会和实际文件对不上（表现为重复抓同一页）。这个脚本直接根据 documents.jsonl
    重建状态，保证「文件里已有的条目」都算已完成。

    用法：
        python scripts/rebuild_state.py --documents data\\output_mcmod\\c0\\documents.jsonl --prefix mcmod
        python scripts/rebuild_state.py --documents data\\output_s0\\documents.jsonl --prefix mcwiki
"""
import argparse
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from base.logger import logger


def rebuild(path, prefix):
    done = {}
    hashes = {}
    duplicates = 0
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            doc_id = record.get("doc_id") or ""
            key = doc_id[len(prefix) + 1:] if doc_id.startswith(prefix + ":") else doc_id
            text = record.get("text") or ""
            sha = record.get("content_sha256") or hashlib.sha256(text.encode("utf-8")).hexdigest()
            if key in done:
                duplicates += 1
            done[key] = {
                "revid": record.get("revision_id"),
                "chars": len(text),
                "hash": sha,
            }
            hashes[sha] = key

    state = {
        "version": 1,
        "done": done,
        "hashes": hashes,
        "updated_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime()),
    }
    state_path = os.path.join(os.path.dirname(path), "_state.json")
    with open(state_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)
    logger.info("重建 %s：done %d 条（文件内重复 %d），hashes %d 条",
                state_path, len(done), duplicates, len(hashes))
    return state


def main():
    parser = argparse.ArgumentParser(description="根据 documents.jsonl 重建 _state.json")
    parser.add_argument("--documents", required=True)
    parser.add_argument("--prefix", default="mcwiki", help="doc_id 的前缀（mcwiki / mcmod / modrinth）")
    args = parser.parse_args()
    rebuild(args.documents, args.prefix)


if __name__ == "__main__":
    main()
