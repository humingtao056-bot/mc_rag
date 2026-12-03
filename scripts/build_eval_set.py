"""扩充评测集：把「问题 + 期望标题」解析成「问题 + 期望 doc_id」。

原来的 16 条是手工挑的（都在 wiki 核心页），统计噪声太大；这里再补 50 条，
覆盖 wiki 机制页、模组、教程、光影、资源包五类。

标题用模糊提示而不是写死 doc_id：数据集的标题里带 ``[IC2]`` 这类前缀，
写死容易挂；脚本按「标题包含提示」找，多个命中时取正文最长的那篇
（通常是主页面而不是消歧义/衍生页），找不到的会列出来让人改提示。

    python scripts/build_eval_set.py            # 生成 data/eval_queries.jsonl
    python scripts/build_eval_set.py --dry-run  # 只看解析结果
"""

from __future__ import annotations

import argparse
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from base.config import config  # noqa: E402

# (问题, 期望标题提示, 备注) —— 追加在原有 16 条之后
EXTRA_QUERIES: list[tuple[str, str, str]] = [
    # ---- wiki：红石与方块机制 ----
    ("红石比较器怎么检测箱子里的物品数量", "红石比较器", "容器信号强度"),
    ("活塞最多能推多少个方块", "活塞", "推动上限"),
    ("侦测器怎么检测方块更新", "侦测器", "面向与脉冲"),
    ("附魔台最高能附到多少级", "附魔台", "30 级机制"),
    ("铁砧修理装备要花多少经验", "铁砧", "累积惩罚"),
    ("酿造台怎么酿治疗药水", "酿造台", "酿造流程"),
    ("信标怎么给周围玩家加力量效果", "信标", "信标金字塔"),
    ("下界合金锭怎么做", "下界合金锭", "升级模板"),
    ("末影龙怎么打", "末影龙", "末地战"),
    ("凋灵怎么召唤", "凋灵", "召唤方式"),
    ("村民怎么繁殖", "村民", "繁殖条件"),
    ("掠夺者袭击是怎么触发的", "袭击", "不祥之兆"),
    ("潮涌核心怎么激活", "潮涌核心", "框架结构"),
    ("高炉和普通熔炉有什么区别", "高炉", "冶炼对比"),
    ("漏斗怎么把物品送进箱子", "漏斗", "传输方向"),
    ("矿车怎么加速", "动力铁轨", "充能与加速"),
    ("鞘翅怎么起飞和加速", "鞘翅", "烟花火箭"),
    ("潜影盒怎么染色", "潜影盒", "染色"),
    ("命令方块怎么用", "命令方块", "基本用法"),
    ("记分板怎么显示在屏幕侧边", "记分板", "sidebar"),
    ("数据包放在哪个文件夹", "数据包", "安装路径"),
    ("结构方块怎么保存建筑", "结构方块", "保存模式"),
    ("蜜蜂怎么采蜜", "蜜蜂", "蜂巢与花粉"),
    ("美西螈怎么驯服", "美西螈", "桶装与繁殖"),
    ("监守者怎么打", "监守者", "战斗策略"),
    ("远古城市在哪里找", "远古城市", "深暗之域"),
    ("试炼密室怎么刷", "试炼密室", "试炼刷怪笼"),
    ("铜块为什么会变绿", "铜块", "氧化"),
    ("紫水晶碎片怎么获得", "紫水晶", "晶洞"),
    # ---- 模组 ----
    # 第四个元素是"同族标题片段"：模组主页正文很短、教程才是答案所在，所以这类题
    # 按"该模组主页 + 任意同族页面"判定命中，而不是只认主页那一个 doc_id。
    ("工业时代2的核反应堆怎么发电", "id:mcmod:class:2", "IC2 核电站", ["工业时代2", "Industrial Craft"]),
    ("匠魂怎么造工具", "id:mcmod:class:683", "Tinkers", ["匠魂", "Tinkers"]),
    ("应用能源2的存储网络怎么搭", "id:mcmod:class:260", "ME 网络", ["应用能源2", "Applied Energistics"]),
    ("植物魔法怎么自动产魔", "id:mcmod:class:332", "魔力池", ["植物魔法", "Botania"]),
    ("神秘时代的研究台怎么用", "id:mcmod:class:956", "研究", ["神秘时代", "Thaumcraft"]),
    ("沉浸工程的焦炉怎么用", "id:mcmod:class:463", "焦炉", ["沉浸工程", "Immersive Engineering"]),
    ("星辉魔法的祭坛怎么建", "id:mcmod:class:639", "祭坛", ["星辉魔法", "Astral Sorcery"]),
    ("热力膨胀的机器怎么供能", "id:mcmod:class:634", "RF 能量", ["热力膨胀", "Thermal Expansion"]),
    ("通用机械的裂变反应堆怎么做", "id:mcmod:class:187", "裂变反应堆", ["通用机械", "Mekanism"]),
    ("血魔法的祭坛怎么升级", "id:mcmod:class:219", "祭坛等级", ["血魔法", "Blood Magic"]),
    # ---- 教程 ----
    ("WorldEdit 怎么复制一片建筑", "WorldEdit", "WE 基础"),
    ("基础红石电路里刻和游戏刻是什么关系", "基础红石电路教程", "时间单位"),
    ("甘蔗怎么自动收割", "甘蔗", "农场设计"),
    ("南瓜农场怎么自动化", "南瓜", "观察者收割"),
    # ---- 光影 / 资源包 ----
    ("BSL 光影怎么调亮度", "BSL", "光影设置"),
    ("Complementary 光影怎么开启光追效果", "Complementary", "shader options"),
    ("Iris 和 OptiFine 有什么区别", "光影", "加载器对比"),
    ("Better Leaves 树叶资源包有什么用", "Better Leaves", "资源包"),
    ("Fresh Animations 需要什么前置模组", "Fresh Animations", "EMF/ETF"),
]


def load_docs(path: str) -> list[dict]:
    docs: list[dict] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            docs.append(record)
    return docs


def resolve(docs: list[dict], hint: str) -> dict | None:
    """标题包含提示的文档里，取标题最短的那篇（再按正文长度打破平手）。

    提示通常就是页面的核心名（"匠魂"、"铁砧"、"数据包"），而教程/衍生页的标题会带一长串
    修饰（"关于如何××× - 匠魂"），按"最短标题优先"能稳定落到主页面；
    正文最长优先会把这类长标题教程选走（"铁砧" 曾经解析成 mcmod 的一篇教程）。

    需要精确指定时，提示写成 ``id:mcmod:class:683`` 这样的 doc_id，直接命中，不做启发式。
    """
    if hint.startswith("id:"):
        target = hint[3:].strip()
        return next((d for d in docs if d.get("doc_id") == target), None)
    needle = hint.lower()
    candidates = [d for d in docs if needle in (d.get("title") or "").lower()]
    if not candidates:
        return None
    return min(candidates, key=lambda d: (len(d.get("title") or ""), -(d.get("char_count") or 0)))


def main() -> int:
    parser = argparse.ArgumentParser(description="扩充召回评测集")
    parser.add_argument("--dataset", default=os.path.join(config.DATA_DIR, "dataset.jsonl"))
    parser.add_argument("--out", default=os.path.join(config.DATA_DIR, "eval_queries.jsonl"))
    parser.add_argument("--backup", default=os.path.join(config.DATA_DIR, "eval_queries_v1.jsonl"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    docs = load_docs(args.dataset)
    print(f"数据集：{len(docs)} 条")

    base: list[dict] = []
    if os.path.exists(args.out):
        with open(args.out, encoding="utf-8") as fh:
            base = [json.loads(line) for line in fh if line.strip()]
        print(f"已有评测：{len(base)} 条")

    existing = {(item.get("query") or "").strip() for item in base}
    added: list[dict] = []
    missing: list[tuple[str, str]] = []

    def build(query: str, hint: str, note: str, family) -> dict | None:
        doc = resolve(docs, hint)
        if not doc:
            return None
        record = {
            "query": query,
            "expected_doc_id": doc["doc_id"],
            "expected_title": doc["title"],
            "note": note,
        }
        if family:
            needles = [needle.lower() for needle in family]
            accepted: list[str] = [doc["doc_id"]]
            for candidate in docs:
                cid = candidate.get("doc_id") or ""
                # 只收该模组的教程：同族子模组（"匠魂扩充"、"匠魂强化"）也是独立页面，
                # 把它们全算命中会把指标灌水。
                if candidate.get("doc_type") != "tutorial":
                    continue
                title = (candidate.get("title") or "").lower()
                if cid and cid not in accepted and any(needle in title for needle in needles):
                    accepted.append(cid)
                    if len(accepted) >= 40:
                        break
            record["expected_doc_ids"] = accepted
        return record

    # 已经写进评测集的老条目也要重新生成：脚本内置的解析规则/同族集合变了以后，
    # 只跳过重复 query 会让旧记录永远停在旧口径上。
    by_query = {entry[0]: entry for entry in EXTRA_QUERIES}
    refreshed: list[dict] = []
    for item in base:
        query = (item.get("query") or "").strip()
        entry = by_query.get(query)
        if entry:
            record = build(entry[0], entry[1], entry[2], entry[3] if len(entry) > 3 else ())
            if record:
                refreshed.append(record)
                continue
        refreshed.append(item)
    base = refreshed
    existing = {(item.get("query") or "").strip() for item in base}

    for entry in EXTRA_QUERIES:
        query, hint, note = entry[0], entry[1], entry[2]
        family = entry[3] if len(entry) > 3 else ()
        if query in existing:
            continue
        record = build(query, hint, note, family)
        if not record:
            missing.append((query, hint))
            continue
        added.append(record)

    for query, hint in missing:
        print(f"未解析：{query}  ← 标题提示 '{hint}'")

    merged = base + added
    print(f"新增 {len(added)} 条，合并后共 {len(merged)} 条，未解析 {len(missing)} 条")
    if args.dry_run:
        for item in added:
            print(f"  {item['query']}  →  {item['expected_doc_id']}")
        return 0 if not missing else 1

    if base and not os.path.exists(args.backup):
        with open(args.backup, "w", encoding="utf-8") as fh:
            for item in base:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(f"旧评测集已备份到 {args.backup}")

    with open(args.out, "w", encoding="utf-8") as fh:
        for item in merged:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    print(f"写入 {args.out}：{len(merged)} 条")
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main())
