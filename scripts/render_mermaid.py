# -*- coding: utf-8 -*-
"""把 docs/agent-architecture.md 里的 Mermaid 图渲染成 PNG（用本机 Edge + unpkg 的 mermaid）。

用法：python scripts/render_mermaid.py --only 1,2
产物：logs/diagram_<n>.png
"""
from __future__ import annotations

import argparse
import html
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "agent-architecture.md"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

PAGE = """<!doctype html>
<meta charset="utf-8">
<style>
  body {{ margin:0; padding:24px; background:#fff; font-family:"Segoe UI","Microsoft YaHei",sans-serif; }}
  #box {{ {size} }}
</style>
<script type="module">
  import mermaid from "https://unpkg.com/mermaid@11/dist/mermaid.esm.min.mjs";
  mermaid.initialize({{ startOnLoad: true, theme: "default", securityLevel: "loose",
                       flowchart: {{ htmlLabels: true, curve: "basis" }},
                       sequence: {{ mirrorActors: false, wrap: true }} }});
</script>
<div id="box"><pre class="mermaid">{code}</pre></div>
"""


def blocks(text: str) -> list[str]:
    return re.findall(r"```mermaid\n(.*?)```", text, re.S)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="逗号分隔的图序号，从 1 开始；默认全部")
    ap.add_argument("--width", type=int, default=1400)
    ap.add_argument("--height", type=int, default=1600)
    args = ap.parse_args()

    found = blocks(DOC.read_text(encoding="utf-8"))
    if not found:
        print("没找到 mermaid 块")
        return 1
    wanted = {int(x) for x in args.only.split(",") if x.strip()} or set(range(1, len(found) + 1))

    out = []
    for idx, code in enumerate(found, 1):
        if idx not in wanted:
            continue
        safe = html.escape(code).replace("&lt;br/&gt;", "<br/>").replace("&lt;br&gt;", "<br>")
        page = ROOT / "logs" / f"_diagram_{idx}.html"
        page.write_text(
            PAGE.format(code=safe, size=f"width:{args.width}px; height:{args.height}px"),
            encoding="utf-8",
        )
        png = ROOT / "logs" / f"diagram_{idx}.png"
        if png.exists():
            png.unlink()
        cmd = [
            EDGE, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
            "--disable-crash-reporter", f"--user-data-dir={ROOT / 'logs' / '_edge_mmd'}",
            f"--window-size={args.width},{args.height}",
            f"--screenshot={png}", "--virtual-time-budget=25000", page.as_uri(),
        ]
        subprocess.run(cmd, capture_output=True)
        ok = png.exists() and png.stat().st_size > 5000
        print(f"图 {idx}: {'OK' if ok else 'FAIL'} {png.name} {png.stat().st_size if png.exists() else 0} 字节")
        out.append(ok)
    return 0 if all(out) else 2


if __name__ == "__main__":
    sys.exit(main())
