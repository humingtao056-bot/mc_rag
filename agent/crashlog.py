"""crash-report 解析：从崩溃日志里抠出版本、加载器、模组清单与特征签名。

只做确定性提取，不做判断——判断交给 setup agent 里的 LLM 节点。
真实 crash-report 的格式在 Forge / NeoForge / Fabric 之间差别不小，这里按
"宽松正则 + 多方言兼容"的方式写，宁可少认也不要抛异常。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 正则

RE_VERSION = re.compile(r"Minecraft Version:\s*([\w.\-+]+)", re.I)
RE_VERSION_ALT = re.compile(r"--fml\.minecraftVersion\s+([\w.\-+]+)", re.I)
RE_LOADER = re.compile(r"(NeoForge|Forge|Fabric Loader|Fabric|Quilt)\s*[: ]\s*([\w.\-+]+)", re.I)
RE_LOADER_BARE = re.compile(r"\b(neoforge|forge|fabric|quilt)\b", re.I)
RE_JAVA = re.compile(r"Java Version:\s*([\w.\-_+]+)")
RE_LAUNCHER = re.compile(r"Launcher Version:\s*([\w.\-+]+)", re.I)
RE_DESC = re.compile(r"Description:\s*(.+)", re.I)
RE_EXC = re.compile(r"^([a-zA-Z_$][\w.$]*(?:Exception|Error|Throwable))(?::\s*(.*))?$", re.M)
RE_AT = re.compile(r"^\s+at\s+([\w.$<>]+)\(", re.M)
RE_CAUSED = re.compile(r"^Caused by:\s+([\w.$]+)(?::\s*(.*))?$", re.M)
RE_MODLINE = re.compile(r"^\s*([a-z0-9_.\-]{2,64})\s*:\s*([^\s]+)\s*$", re.M)
RE_MODNAME = re.compile(r"^\s*[-–]\s*([a-z0-9_.\-]{2,64})\s+([\w.\-+]+)\s*$", re.M)
RE_FML_MOD = re.compile(r"--fml\.mods\s+([^\s]+)", re.I)

# 常见崩溃签名：命中就给出"最可能的方向"，仍然交给 LLM 复核
SIGNATURES: list[tuple[str, str, str]] = [
    (r"java\.lang\.OutOfMemoryError", "out_of_memory", "内存不足（堆或显存），与模组内容本身无关"),
    (r"DuplicateModsFoundException|Found duplicate mods", "duplicate_mods", "同一个模组装了多份（常见于同时放进 mods 与版本目录）"),
    (r"Missing or unsupported mandatory dependencies|MissingDependencyException", "missing_dependency", "缺少前置模组或版本不满足依赖声明"),
    (r"Incompatible mod set|IncompatibleModSetException", "incompatible_set", "模组集合不可满足（多个模组互相要求不同版本）"),
    (r"Mixin apply failed|mixin\.injection|MixinTransformerError", "mixin_conflict", "Mixin 注入冲突，通常是两个模组改了同一个方法"),
    (r"NoSuchMethodError|NoClassDefFoundError|AbstractMethodError", "api_mismatch", "调用了不存在的方法/类，通常是模组与游戏版本或前置版本不匹配"),
    (r"java\.lang\.ClassCastException", "class_cast", "类型转换失败，多为模组间数据格式不兼容"),
    (r"java\.lang\.StackOverflowError", "stack_overflow", "递归过深，常见于方块/实体更新逻辑互相触发"),
    (r"Exception ticking|Ticking entity|Ticking block entity", "ticking", "某个实体/方块实体在 tick 时崩溃，日志里通常带具体坐标与 ID"),
    (r"Exception loading|Failed to load|error loading", "loading", "资源/数据包加载失败"),
    (r"GL |OpenGL|RenderSystem|shader", "render", "渲染层问题（显卡驱动、光影、渲染类模组）"),
    (r"java\.nio\.file|AccessDeniedException|FileSystemException", "io", "文件读写失败（权限、路径、磁盘空间）"),
    (r"Watchdog|server has not responded", "watchdog", "服务端卡死触发看门狗"),
    (r"Exit code -?1073741819|SIGSEGV|EXCEPTION_ACCESS_VIOLATION", "native_crash", "JVM 原生崩溃，通常是驱动或原生库问题"),
]


@dataclass
class CrashReport:
    """一份崩溃日志的结构化视图。"""

    version: str = ""
    loader: str = ""
    loader_version: str = ""
    java_version: str = ""
    launcher: str = ""
    description: str = ""
    exception: str = ""
    exception_message: str = ""
    caused_by: list[str] = field(default_factory=list)
    stack_top: list[str] = field(default_factory=list)
    mods: dict[str, str] = field(default_factory=dict)
    signatures: list[str] = field(default_factory=list)
    raw_chars: int = 0

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "loader": self.loader,
            "loader_version": self.loader_version,
            "java_version": self.java_version,
            "launcher": self.launcher,
            "description": self.description,
            "exception": self.exception,
            "exception_message": self.exception_message,
            "caused_by": self.caused_by[:3],
            "stack_top": self.stack_top[:8],
            "mods": dict(sorted(self.mods.items())),
            "mod_count": len(self.mods),
            "signatures": self.signatures,
            "raw_chars": self.raw_chars,
        }

    def brief(self, max_mods: int = 40) -> str:
        """给 LLM 看的紧凑描述（避免把整份日志塞进上下文）。"""
        lines = []
        if self.version:
            lines.append(f"游戏版本：{self.version}")
        if self.loader:
            lines.append(f"加载器：{self.loader} {self.loader_version}".strip())
        if self.java_version:
            lines.append(f"Java：{self.java_version}")
        if self.description:
            lines.append(f"崩溃描述：{self.description}")
        if self.exception:
            lines.append(f"异常：{self.exception}" + (f" — {self.exception_message}" if self.exception_message else ""))
        for item in self.caused_by[:3]:
            lines.append(f"Caused by：{item}")
        if self.stack_top:
            lines.append("栈顶：")
            lines.extend(f"  at {frame}" for frame in self.stack_top[:6])
        if self.mods:
            shown = list(self.mods.items())[:max_mods]
            lines.append(f"模组（{len(self.mods)} 个）：" + "，".join(f"{k}@{v}" for k, v in shown))
        return "\n".join(lines)


def _first(pattern: re.Pattern, text: str) -> str:
    match = pattern.search(text)
    return match.group(1).strip() if match else ""


def parse_mods(text: str) -> dict[str, str]:
    """抓模组清单。

    真实日志里有三种写法：
      1. FML 参数：--fml.mods "modid:version,modid:version"
      2. 列表：`- modid 1.2.3`（NeoForge 的 mod list 段）
      3. 表格：`   modid : 1.2.3`
    """
    mods: dict[str, str] = {}
    for match in RE_FML_MOD.finditer(text):
        for pair in re.split(r"[,\s]+", match.group(1)):
            if ":" in pair:
                name, _, ver = pair.partition(":")
                if 2 <= len(name) <= 64:
                    mods.setdefault(name, ver or "?")
    for name, ver in RE_MODLINE.findall(text):
        if name.lower() in {"minecraft", "forge", "neoforge", "fabric", "java", "launcher"}:
            continue
        mods.setdefault(name, ver)
    for name, ver in RE_MODNAME.findall(text):
        mods.setdefault(name, ver)
    return mods


def parse(text: str) -> CrashReport:
    """解析崩溃日志。任何一步失败都不影响其它字段，最后返回已解析到的部分。"""
    text = text or ""
    report = CrashReport(raw_chars=len(text))

    report.version = _first(RE_VERSION, text) or _first(RE_VERSION_ALT, text)
    loader_match = RE_LOADER.search(text)
    if loader_match:
        report.loader, report.loader_version = loader_match.group(1), loader_match.group(2)
    else:
        # 栈里的包名比"fabric-api 这个模组名"可靠得多：先看调用栈，再看裸词
        stack_loader = ""
        if "net.neoforged" in text:
            stack_loader = "neoforge"
        elif "net.minecraftforge" in text:
            stack_loader = "forge"
        elif "net.fabricmc" in text:
            stack_loader = "fabric"
        elif "org.quiltmc" in text:
            stack_loader = "quilt"
        if stack_loader:
            report.loader = stack_loader
        else:
            bare = RE_LOADER_BARE.search(text)
            if bare:
                report.loader = bare.group(1).lower()
    report.java_version = _first(RE_JAVA, text)
    report.launcher = _first(RE_LAUNCHER, text)
    report.description = _first(RE_DESC, text)

    exc = RE_EXC.search(text)
    if exc:
        report.exception = exc.group(1)
        report.exception_message = (exc.group(2) or "").strip()[:300]

    report.caused_by = [
        (name + (f": {msg}" if msg else ""))[:300] for name, msg in RE_CAUSED.findall(text)
    ]
    report.stack_top = RE_AT.findall(text)[:20]
    report.mods = parse_mods(text)
    report.signatures = [sid for pattern, sid, _ in SIGNATURES if re.search(pattern, text, re.I)]
    return report


def explain_signatures(signatures: list[str]) -> list[str]:
    """把签名 id 翻成一句人话（给前端和兜底答案用）。"""
    table = {sid: hint for _, sid, hint in SIGNATURES}
    return [f"{sid}：{table[sid]}" for sid in signatures if sid in table]
