"""创作类产物：红石时序计算 + 数据包打包。

两个原则：
1. **能算的不要问模型**。红石延迟是纯算术（1 档 = 2 游戏刻），让模型算迟早出错。
2. **产物要能直接用**。数据包打成 zip、带 pack.mcmeta，下载下来丢进 datapacks/ 就能跑。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import zipfile
from dataclasses import dataclass, field

ARTIFACT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "artifacts")

# 红石元件的最小延迟（游戏刻）
REPEATER_MIN = 1  # 1 档 = 2 刻，见下
COMPONENT_TICKS = {
    "repeater": 2,  # 每档 2 刻（1 档=2，4 档=8）
    "torch": 2,  # 红石火把翻转 1 刻，但作为反相器通常算 2 刻
    "observer": 2,  # 侦测器脉冲 1 刻 + 传播
    "comparator": 1,
    "piston": 1,
}
TICKS_PER_SECOND = 20


@dataclass
class RedstonePlan:
    target_ticks: int
    seconds: float
    repeaters: list[int] = field(default_factory=list)
    remainder: int = 0
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "target_ticks": self.target_ticks,
            "seconds": round(self.seconds, 2),
            "repeaters": self.repeaters,
            "remainder_ticks": self.remainder,
            "note": self.note,
        }


def plan_delay(ticks: int) -> RedstonePlan:
    """把目标延迟拆成中继器档位。

    每个中继器最多 4 档 = 8 刻，所以贪心拆最大档，余数用火把/比较器补。
    这不是唯一解，但足够稳定、好解释。
    """
    ticks = max(0, int(ticks))
    plan = RedstonePlan(target_ticks=ticks, seconds=ticks / TICKS_PER_SECOND)
    remaining = ticks
    while remaining >= 2:
        delay = min(8, (remaining // 2) * 2)
        plan.repeaters.append(delay)
        remaining -= delay
        if len(plan.repeaters) > 64:  # 防止有人输入天文数字
            break
    plan.remainder = remaining
    parts = [f"{len(plan.repeaters)} 个中继器（" + "+".join(str(d) for d in plan.repeaters) + " 刻）"] if plan.repeaters else []
    if remaining:
        parts.append(f"{remaining} 刻余数（用红石火把/比较器补）")
    plan.note = "串接：" + "，".join(parts) if parts else "无需延迟元件"
    if ticks % 2:
        plan.note += "；目标为奇数刻，单靠中继器做不到，需要配合火把或半砖"
    return plan


# ---------------------------------------------------------------- 数据包

PACK_FORMATS = [
    ("1.21.5", 71),
    ("1.21.4", 61),
    ("1.21.2", 57),   # 1.21.2 / 1.21.3
    ("1.21", 48),     # 1.21 / 1.21.1
    ("1.20.5", 41),   # 1.20.5 / 1.20.6
    ("1.20", 15),
    ("1.19", 12),
    ("1.18", 8),
]
DEFAULT_PACK_FORMAT = 48  # 素材默认按 1.21.1 算


def _parse_version(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(version or "").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def pack_format_for(version: str) -> int:
    """按游戏版本算 pack_format。1.21.x 各小版本包格式不同，按三段版本号比较。"""
    parsed = _parse_version(version)
    if parsed == (0, 0, 0):
        return DEFAULT_PACK_FORMAT
    for floor, fmt in PACK_FORMATS:
        if parsed >= _parse_version(floor):
            return fmt
    return PACK_FORMATS[-1][1]


def known_pack_format(version: str) -> bool:
    """版本号能否对上表——对不上说明是猜的，得让用户核对。"""
    parsed = _parse_version(version)
    if parsed == (0, 0, 0):
        return False
    return parsed >= _parse_version("1.18")


def build_datapack(name: str, namespace: str, functions: dict[str, list[str]], version: str = "1.21") -> dict:
    """把函数文件打成 zip。

    functions: {"tick": ["say hi", ...], "give_apple": ["give @p apple", ...]}
    约定：键名 tick/load 会自动写进 minecraft/tags/function 下，其余放 functions/。
    """
    namespace = "".join(ch for ch in namespace if ch.isalnum() or ch in "_-.") or "mcrag"
    safe_name = "".join(ch for ch in name if ch.isalnum() or ch in "_-.") or "mcrag_pack"
    files: dict[str, str] = {}

    meta = {
        "pack": {
            "pack_format": pack_format_for(version),
            "description": f"{name}（由 MC_RAG Agent 生成）",
        }
    }
    files["pack.mcmeta"] = json.dumps(meta, ensure_ascii=False, indent=2)

    for func_name, lines in functions.items():
        body = "\n".join(line.strip() for line in lines if line.strip())
        path = f"data/{namespace}/function/{func_name}.mcfunction"
        files[path] = body + ("\n" if body else "")
        if func_name in {"tick", "load"}:
            tag = {
                "values": [f"{namespace}:{func_name}"],
            }
            files[f"data/minecraft/tags/function/{func_name}.json"] = json.dumps(tag, ensure_ascii=False, indent=2)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in sorted(files.items()):
            archive.writestr(path, content)
    payload = buffer.getvalue()

    digest = hashlib.sha1(payload).hexdigest()[:12]
    os.makedirs(ARTIFACT_DIR, exist_ok=True)
    filename = f"{safe_name}-{digest}.zip"
    target = os.path.join(ARTIFACT_DIR, filename)
    with open(target, "wb") as handle:
        handle.write(payload)

    return {
        "kind": "datapack",
        "id": digest,
        "name": safe_name,
        "namespace": namespace,
        "version": version,
        "pack_format": meta["pack"]["pack_format"],
        "file": target,
        "filename": filename,
        "bytes": len(payload),
        "files": sorted(files),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


# ---------------------------------------------------------------- 校验

ALLOWED_COMMANDS = {
    "say", "tellraw", "give", "tp", "teleport", "execute", "summon", "kill", "effect",
    "scoreboard", "tag", "setblock", "fill", "clone", "data", "function", "schedule",
    "title", "playsound", "particle", "spawnpoint", "setworldspawn", "time", "weather",
    "gamerule", "difficulty", "clear", "enchant", "xp", "advancement", "loot", "ride",
    "damage", "attribute", "item", "bossbar", "team", "worldborder", "forceload", "seed",
    "list", "me", "msg", "tell", "trigger", "return", "random", "place", "fillbiome",
}


def validate_command(line: str) -> tuple[bool, str]:
    """只做静态检查：命令名在白名单、括号配平、引号成对。

    注意：mcfunction 里的命令**不带** `/`，而聊天框里的带 —— 两种都接受。
    """
    text = line.strip()
    if not text or text.startswith("#"):
        return True, ""
    if text.startswith("/"):
        text = text[1:].strip()
    if not text:
        return False, "只有斜杠没有命令"
    name = text.split()[0].lower() if text else ""
    if name not in ALLOWED_COMMANDS:
        return False, f"未知命令：{name}"
    if text.count("{") != text.count("}"):
        return False, "花括号不配对（NBT 多半写坏了）"
    if text.count("[") != text.count("]"):
        return False, "方括号不配对"
    if text.count('"') % 2:
        return False, "引号数量为奇数"
    return True, ""


FUNCTION_REF = re.compile(r"\bfunction\s+([a-z0-9_.\-]+):([a-z0-9_./\-]+)", re.I)


def validate_functions(functions: dict[str, list[str]], namespace: str = "") -> list[dict]:
    """命令白名单/配平 + 函数间引用是否真的存在。

    第二项很关键：模型很容易写出 `function ns:tick_loop` 却没给对应函数文件，
    这种包能装进存档、也能通过语法校验，但一触发就静默失败。
    """
    problems: list[dict] = []
    for func_name, lines in functions.items():
        for index, line in enumerate(lines, 1):
            ok, message = validate_command(line)
            if not ok:
                problems.append({"function": func_name, "line": index, "code": line, "error": message})

    if namespace:
        available = {name.lower() for name in functions}
        for func_name, lines in functions.items():
            for index, line in enumerate(lines, 1):
                for match in FUNCTION_REF.finditer(line):
                    ns, target = match.group(1), match.group(2).lower()
                    if ns.lower() != namespace.lower():
                        problems.append(
                            {
                                "function": func_name,
                                "line": index,
                                "code": line,
                                "error": f"调用了别的命名空间 {ns}:{target}（包内没有它）",
                            }
                        )
                    elif target not in available:
                        problems.append(
                            {
                                "function": func_name,
                                "line": index,
                                "code": line,
                                "error": f"调用了不存在的函数 {ns}:{target}",
                            }
                        )
    return problems


OBJECTIVE_ADD = re.compile(r"\bscoreboard\s+objectives\s+add\s+([A-Za-z0-9_.\-]+)\s+(\w+)", re.I)
TRIGGER_USE = re.compile(r"\btrigger\s+([A-Za-z0-9_.\-]+)", re.I)
SCORE_USE = re.compile(r"\bscore\s+[@#A-Za-z0-9_.\-]+\s+([A-Za-z0-9_.\-]+)\s+matches", re.I)


def validate_objectives(functions: dict[str, list[str]]) -> list[dict]:
    """计分板目标必须先声明再用。

    模型最常犯的错：`tick` 里写 `execute if score #t apple_timer matches 100..`，
    而 `load` 里忘了 `scoreboard objectives add apple_timer dummy`。
    这种包不报错，只是永远不触发——比报错更难查。
    """
    declared: dict[str, str] = {}
    problems: list[dict] = []
    for lines in functions.values():
        for line in lines:
            for match in OBJECTIVE_ADD.finditer(str(line)):
                declared[match.group(1).lower()] = match.group(2).lower()

    for func_name, lines in functions.items():
        for index, line in enumerate(lines, 1):
            code = str(line)
            for match in TRIGGER_USE.finditer(code):
                name = match.group(1).lower()
                obj_type = declared.get(name)
                if obj_type is None:
                    problems.append(
                        {"function": func_name, "line": index, "code": code,
                         "error": f"计分板 {name} 没有用 scoreboard objectives add 声明过"}
                    )
                elif obj_type != "trigger":
                    problems.append(
                        {"function": func_name, "line": index, "code": code,
                         "error": f"用 trigger 触发的计分板 {name} 类型是 {obj_type}，必须是 trigger"}
                    )
            for match in SCORE_USE.finditer(code):
                name = match.group(1).lower()
                if name in declared:
                    continue
                problems.append(
                    {
                        "function": func_name,
                        "line": index,
                        "code": code,
                        "error": f"计分板 {name} 没有用 scoreboard objectives add 声明过",
                    }
                )
    return problems


def list_artifacts(limit: int = 20) -> list[dict]:
    if not os.path.isdir(ARTIFACT_DIR):
        return []
    items = []
    for name in os.listdir(ARTIFACT_DIR):
        path = os.path.join(ARTIFACT_DIR, name)
        if not name.endswith(".zip"):
            continue
        stat = os.stat(path)
        items.append({"filename": name, "bytes": stat.st_size, "mtime": int(stat.st_mtime)})
    items.sort(key=lambda item: item["mtime"], reverse=True)
    return items[:limit]
