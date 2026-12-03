"""意图分类客户端（调用本地 BERT 服务）。

模型本身跑在 conda + torch 的环境里（``scripts/serve_local_intent.py``），主工程只做 HTTP 调用，
这样 Python 3.12 侧仍然零第三方依赖。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_URL = os.environ.get("MC_RAG_INTENT_URL", "http://127.0.0.1:8102")

# 领域词表：分类器对"英文专名开头的短问句"容易过判为非专业（实测 Iris/OptiFine、
# Fresh Animations 都以 0.99 的置信度被判成闲聊，因为负样本里有大量英文技术名词）。
# 命中这些词就直接当专业问题放行进 RAG——宁可多检索一次，也不要把真问题挡在门外。
MC_TERMS: tuple[str, ...] = (
    # 原版机制与玩法
    "红石", "命令方块", "计分板", "附魔", "酿造", "刷怪笼", "刷怪塔", "活塞", "漏斗",
    "观察者", "比较器", "中继器", "发射器", "投掷器", "铁轨", "矿车", "信标", "末影",
    "末地", "下界", "地狱", "凋灵", "苦力怕", "僵尸", "骷髅", "溺尸", "美西螈", "嗅探兽",
    "骆驼", "犰狳", "铜傀儡", "旋风人", "沼骸", "监守者", "循声守卫", "村民", "掠夺者",
    "铁傀儡", "雪傀儡", "鞘翅", "潜影盒", "蜜块", "粘液块", "酿造台", "熔炉", "烟熏炉",
    "高炉", "附魔台", "铁砧", "砂轮", "织布机", "制图台", "讲台", "锻造台", "营火", "蜂箱",
    "下界合金", "钻石装备", "紫水晶", "幽匿", "回响碎片", "远古城市", "要塞", "林地府邸",
    "远古残骸", "刷怪笼矿车", "生存模式", "创造模式", "硬核模式", "极限模式", "和平模式",
    "成就", "进度", "皮肤", "披风", "服务器", "白名单", "数据包", "资源包", "材质包",
    "光影", "种子", "种子码", "区块", "生物群系", "结构", "传送门", "末地传送门", "天界",
    # 模组 / 光影 / 工具（英文专名，大小写不敏感）
    "minecraft", "我的世界", "mc", "java版", "基岩版", "教育版", "optifine", "iris",
    "sodium", "bsl", "seus", "complementary", "reimagined", "fresh animations",
    "better leaves", "worldedit", "worldguard", "jei", "rei", "ae2", "applied energistics",
    "gtnh", "gregtech", "ic2", "industrial craft", "create", "tinkers", "匠魂", "botania",
    "thaumcraft", "mekanism", "thermal", "immersive engineering", "astral sorcery",
    "blood magic", "forestry", "twilight forest", "暮色森林", "optifabric", "fabric",
    "forge", "neoforge", "quilt", "curseforge", "modrinth", "整合包", "模组", "mod",
    "光影包", "着色器", "shader", "resourcepack", "资源包", "服务端", "客户端",
)


def has_mc_term(text: str) -> bool:
    """问题里是否出现明确的 Minecraft 领域词（英文按小写比较）。"""
    lowered = (text or "").lower()
    return any(term in lowered for term in MC_TERMS)


class IntentError(RuntimeError):
    """意图服务不可用或返回异常。"""


class IntentClient:
    def __init__(self, base_url: str = DEFAULT_URL, timeout: float = 10.0, retries: int = 1):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = max(1, retries)

    def _post(self, path: str, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_error: Exception | None = None
        for attempt in range(self.retries):
            request = urllib.request.Request(
                self.base_url + path,
                data=body,
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:200]
                last_error = IntentError(f"意图服务返回 {exc.code}：{detail}")
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = IntentError(
                    f"连不上意图服务 {self.base_url}（先跑 scripts/serve_local_intent.py）：{exc}"
                )
            if attempt + 1 < self.retries:
                time.sleep(0.5 * (attempt + 1))
        raise last_error or IntentError("意图服务调用失败")

    def available(self) -> bool:
        try:
            with urllib.request.urlopen(self.base_url + "/health", timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("ok"))
        except Exception:  # noqa: BLE001 - 探活失败就当作不可用
            return False

    def classify(self, text: str) -> dict:
        """返回 ``{"label": 0|1, "label_name": ..., "score": float}``。"""
        return self._post("/intent", {"text": text})
