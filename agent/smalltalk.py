"""招呼语 / 感谢语 / 道别 / 自我介绍：规则命中就套模板，不查库、不调模型。

为什么要单独一层：这些句子在意图分类里会走"闲聊"分支，虽然不检索，但仍要
花一次大模型调用（约 0.9 秒 + token 费用），而答案其实是固定的。放在最前面
当闸门，命中就几毫秒返回。

判定故意很严——宁可不命中（退回原来的闲聊分支），也不能把真问题吞掉：
1. 整句（或按标点切开的每一小段）都必须**完整**是招呼语，不做子串匹配；
2. 出现疑问词、长度超过 30 字、含 Minecraft 术语，一律不接；
3. 最多 3 段，超了就当正常提问。
"""

from __future__ import annotations

import hashlib
import re

# 句子切分：中文/英文标点与换行
_SPLIT = re.compile(r"[，,。.；;！!？?~～…\s]+")
_STRIP = "的一下了哈呀啊哇呢吧嘛哦喔诶嘿嗯 "

# 每个类别：整段必须匹配（fullmatch），所以这里不用写 ^ $
_PATTERNS: dict[str, re.Pattern] = {
    "greeting": re.compile(
        r"(?:你|您)?好(?:呀|啊|哇|哈|呢)?"
        r"|你好吗"
        r"|hi|hello|hey|halo"
        r"|哈喽|哈啰|嗨|在吗|在不在|有人吗"
        r"|早安|早上好|早|上午好|中午好|下午好|晚上好"
    ),
    "thanks": re.compile(
        r"(?:非常|十分|太|真的|很)?(?:谢谢|感谢|多谢|谢了|谢啦)(?:你|您|啦|了|哈)?"
        r"|thanks|thankyou|thx|thks|3q|ty"
    ),
    "farewell": re.compile(
        r"再见|拜拜|掰掰|bye|byebye|goodbye|seeyou|回头见|下次见|晚安|我先走了|先这样"
    ),
    "identity": re.compile(
        r"你是谁|你叫什么(?:名字)?|你是什么(?:东西|模型|ai)|自我介绍(?:一下)?|介绍一下你自己|你用的什么模型"
    ),
    "capability": re.compile(
        r"你能做什么|你会什么|能干什么|有什么功能|都有什么功能|怎么用你|如何使用你|help|帮助"
    ),
}

# 说明：不额外挂"疑问词黑名单"——判定用的是整段 fullmatch，"你好，红石中继器怎么调延迟"
# 这一段根本匹配不上，自然退回正常问答；反过来 "你叫什么名字" 得能命中，
# 挂黑名单会把"什么"一起误伤。

# 每个类别的模板：用句子哈希选一条，同一句话每次答复稳定
_TEMPLATES: dict[str, list[str]] = {
    "greeting": [
        "你好！我是 MC_RAG 的 Minecraft 知识助手。\n可以问我红石/机制、模组用法、光影资源包、崩溃排障，也能让我生成数据包或命令。",
        "嗨，来了。\n有 Minecraft 的问题直接问，我会按知识库里的原文回答并标出处；说\"崩了\"可以贴日志让我定位模组。",
        "你好呀。\n查机制、看模组、配光影、排崩溃、做数据包——这五类都能接，直接说需求就行。",
    ],
    "thanks": [
        "不客气，能帮上就好。还有别的随时问。",
        "不用谢～有后续问题（版本、搭配、报错）继续贴给我就行。",
        "应该的。要是还有对不上的地方，把版本或日志发我，我再核一遍。",
    ],
    "farewell": [
        "回头见，玩得开心。下次有问题随时来。",
        "拜拜～ 存档记得备份，装模组前留个还原点。",
        "晚安，早点休息。",
    ],
    "identity": [
        "我是 MC_RAG 的知识助手：底下是 2 万多篇中文 Minecraft 资料（Wiki、MC百科、Modrinth），"
        "回答依据检索到的原文并标 [n] 出处。\n除了问答，我还能解析崩溃日志、生成数据包、打理这个社区。",
        "MC_RAG——一个只管 Minecraft 的问答 Agent。\n检索用混合召回（向量 + 关键词）+ 重排，生成由大模型完成，每条结论都能点回原文。",
    ],
    "capability": [
        "四件事：\n1. **知识问答**——机制、模组、光影，答案带原文引用；\n2. **崩溃排障**——贴 crash-report，我解析版本/加载器/模组并核兼容性；\n3. **创作**——数据包、命令、红石时序，直接给可下载的 zip；\n4. **社区**——发帖、评论、收藏。",
        "我能查（带引用的知识问答）、能修（崩溃日志定位到具体模组）、能做（数据包/命令/红石电路）、能聊（这个社区）。\n不确定该用哪个就随便说，我会自己分流。",
    ],
}


def _normalize(text: str) -> str:
    """小写、去空白、去首尾的语气词和标点。"""
    out = (text or "").strip().lower()
    out = re.sub(r"\s+", "", out)
    return out.strip(_STRIP + "，,。.！!？?~～…")


def _classify(segment: str) -> str:
    for name, pattern in _PATTERNS.items():
        if pattern.fullmatch(segment):
            return name
    return ""


def _pick(category: str, seed: str) -> str:
    options = _TEMPLATES.get(category) or []
    if not options:
        return ""
    digest = hashlib.sha1(seed.encode("utf-8")).digest()
    return options[digest[0] % len(options)]


def reply(question: str) -> dict | None:
    """命中返回 {"category", "categories", "text"}，否则 None。"""
    raw = (question or "").strip()
    if not raw or len(raw) > 30:
        return None
    try:
        from llm.intent import has_mc_term

        if has_mc_term(raw):
            return None
    except Exception:  # 词表不可用不影响主流程
        pass

    normalized = _normalize(raw)
    if not normalized:
        return None
    segments = [seg for seg in (_normalize(part) for part in _SPLIT.split(raw)) if seg]
    if not segments or len(segments) > 3:
        return None

    categories: list[str] = []
    for segment in segments:
        name = _classify(segment)
        if not name:
            return None  # 有一段不是招呼语，说明这是正常提问
        if name not in categories:
            categories.append(name)

    primary = categories[0]
    text = _pick(primary, normalized)
    # "谢谢，再见" 这种：主模板之后补一句道别，别丢信息
    if "thanks" in categories and primary != "thanks":
        text = text + "\n\n" + _pick("thanks", normalized)
    if "farewell" in categories and primary != "farewell":
        text = text + "\n\n" + _pick("farewell", normalized)
    if not text:
        return None
    return {"category": primary, "categories": categories, "text": text}
