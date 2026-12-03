"""判断"这到底是不是 Minecraft 的崩溃/报错日志"。

排障 Agent 会花掉十几次模型调用和几十秒时间，如果谁贴一段自己业务的 Java/Python 报错进来，
既白烧钱也会污染结论。所以先过一道**确定性闸门**：只看文本特征，不打模型，几十微秒出结果。

打分思路：

- **强证据**（Minecraft 崩溃报告头、`net.minecraft.*` 栈帧、Fabric/NeoForge 包名、
  `Suspected Mods`、`--fml.mods`、`Minecraft Version:`）——单条基本就够定案；
- **弱证据**（裸词 forge/fabric、`BlockEntity` 之类）；
- **反向证据**（Python traceback、Node 的 `node_modules` 栈、Go 的 goroutine、Rust panic、
  Spring 的 `org.springframework`）——出现就扣分，用来挡住"拿别的项目日志来灌"的情况。

判定：`score >= 4` 且至少一条强证据 → 认为是 MC 日志；否则拒绝，并把证据原样返回，
方便前端告诉用户"你贴的是 Python 报错"。
"""

from __future__ import annotations

import re

# (正则, 权重, 说明)
STRONG: list[tuple[str, int, str]] = [
    (r"-{2,}\s*Minecraft Crash Report\s*-{2,}", 6, "Minecraft 崩溃报告头"),
    (r"//\s*(?:Don't be sad, have a hug!|Sorry :\(|This doesn't make sense)", 4, "崩溃报告的固定提示行"),
    (r"\bnet\.minecraft\.[\w.$]+", 4, "net.minecraft 调用栈"),
    (r"\bnet\.fabricmc\.[\w.$]+", 4, "Fabric 调用栈"),
    (r"\bnet\.neoforged\.[\w.$]+", 4, "NeoForge 调用栈"),
    (r"\bnet\.minecraftforge\.[\w.$]+", 4, "Forge 调用栈"),
    (r"\borg\.spongepowered\.asm\.mixin\b", 3, "Mixin 注入栈"),
    (r"\bSuspected Mods?\s*:", 4, "崩溃报告里的可疑模组段"),
    (r"--fml\.mods\b", 4, "FML 启动参数"),
    (r"\bMinecraft Version\s*:", 4, "日志里的 Minecraft 版本行"),
    (r"\bFML\b|\bFMLLoader\b|\bModLauncher\b", 3, "Forge 模组加载器"),
    (r"\bmods\.toml\b|\bmods/[\w.\-]+\.jar\b", 3, "mods 目录 / mods.toml"),
    (r"\bcrash-reports[/\\]", 2, "crash-reports 路径"),
    (r"\bMinecraftForge\b|\bNeoForge\b", 2, "加载器名"),
]

WEAK: list[tuple[str, int, str]] = [
    (r"(?i)\b(neoforge|fabric|quilt|forge)\b", 1, "加载器关键词"),
    (r"\bBlockEntity\b|\bEntityTicking\b|\bServerLevel\b|\bWorldgenRegistry\b", 2, "Minecraft 类名"),
    (r"\[(?:main|Render thread|Server thread|Worker-Main-\d+)/[A-Z]+\]", 2, "Minecraft 日志线程行"),
    (r"(?i)\bvanilla\b.*\bmods?\b|\bmods?\b.*\bvanilla\b", 1, "模组语境"),
    (r"(?i)\b(optifine|sodium|iris|create|ae2|botania)\b", 1, "常见模组名"),
]

NEGATIVE: list[tuple[str, int, str]] = [
    (r"Traceback \(most recent call last\)", 4, "Python 异常栈"),
    (r"(?m)^\s*File \"[^\"]+\", line \d+", 2, "Python 栈帧"),
    (r"\bnode_modules[/\\]", 3, "Node.js 依赖栈"),
    (r"\bat\s+(?:Object\.)?<?anonymous>?\s*\(/", 2, "Node.js 栈"),
    (r"panic: runtime error|\bgoroutine \d+ \[running\]", 4, "Go 崩溃"),
    (r"thread '[\w:]+' panicked at", 4, "Rust panic"),
    (r"Unhandled exception\. System\.\w+", 4, ".NET 异常"),
    (r"\borg\.springframework\b|\bspringframework\b", 3, "Spring 栈"),
    (r"\bcom\.(?:example|alibaba|google)\.", 1, "业务 Java 包名"),
    (r"\bDjango\b|\bFlask\b|\bFastAPI\b", 2, "Web 框架名"),
    (r"\borg\.apache\.(?:catalina|tomcat|kafka|hadoop)\b", 3, "Java 中间件栈"),
    (r"(?i)\bsegmentation fault\b(?!.*minecraft)", 1, "通用段错误"),
    (r"^\s*#+\s*(?:Error|Traceback)", 1, "自定义报错标题"),
]

RE_CRASH_HEADER = re.compile(r"-{2,}\s*Minecraft Crash Report\s*-{2,}", re.I)
RE_LOG_LINES = re.compile(r"\[(?:main|Render thread|Server thread|Worker-Main-\d+)/(?:INFO|WARN|ERROR|FATAL)\]")


def _hits(rules, text):
    out = []
    for pattern, weight, label in rules:
        if re.search(pattern, text):
            out.append({"label": label, "weight": weight})
    return out


def classify(text: str) -> dict:
    """返回 {'is_mc', 'score', 'confidence', 'kind', 'evidence', 'negatives', 'chars'}。"""
    raw = text or ""
    # 只看前 60 万字符：再长的日志后面也基本是重复栈
    sample = raw[:600_000]
    chars = len(raw.strip())

    strong = _hits(STRONG, sample)
    weak = _hits(WEAK, sample)
    negative = _hits(NEGATIVE, sample)

    score = sum(h["weight"] for h in strong) + sum(h["weight"] for h in weak) - sum(h["weight"] for h in negative)
    score = max(0, min(score, 24))

    has_strong = bool(strong)
    is_mc = chars >= 40 and score >= 4 and has_strong

    if RE_CRASH_HEADER.search(sample):
        kind = "crash_report"
    elif RE_LOG_LINES.search(sample) or "Minecraft Version" in sample:
        kind = "game_log"
    elif has_strong:
        kind = "stack_trace"
    else:
        kind = "unknown"

    # 置信度：分数映射到 0–1，强证据不足时压到 0.35 以下
    confidence = round(min(0.99, score / 14), 2)
    if not has_strong:
        confidence = min(confidence, 0.35)
    if chars < 40:
        confidence = 0.0

    return {
        "is_mc": is_mc,
        "score": score,
        "confidence": confidence,
        "kind": kind,
        "chars": chars,
        "evidence": [h["label"] for h in strong][:6] + [h["label"] for h in weak][:3],
        "negatives": [h["label"] for h in negative][:4],
    }


def explain(result: dict) -> str:
    """给用户看的一句话。"""
    if result["is_mc"]:
        return "已识别为 Minecraft 崩溃/报错日志"
    if result["negatives"]:
        return "看起来不是 Minecraft 的日志（检测到 " + "、".join(result["negatives"]) + "）"
    if result["chars"] < 40:
        return "内容太短，看不出是什么"
    return "没有找到 Minecraft 的日志特征，无法确认这是游戏崩溃"
