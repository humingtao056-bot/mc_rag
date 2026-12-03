"""生成意图分类的训练数据（专业 / 非专业）。

背景：参考模板 ``Rag_qa`` 里有一个"意图识别"环节——先用微调过的 BERT 判断问题是不是
本领域专业问题，非专业（闲聊、别的技术栈、别的游戏）直接交给大模型，不进检索。
我们没有这份标注数据，只能用对话模型批量造，再人工抽检。

标签：
- ``1`` 专业：Minecraft 游戏内容（方块/物品/生物/机制/红石/命令/附魔/酿造/模组/光影/资源包/
  教程/整合包/服务器玩法…）
- ``0`` 非专业：打招呼、闲聊、情绪表达、与游戏无关的技术问题（Python/前端/数据库）、
  别的游戏、无关生活问题

用法::

    $env:DEEPSEEK_API_KEY='sk-...'
    python scripts/gen_intent_data.py --per-class 400 --out data/intent_train.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llm.chat import ChatClient, ChatError  # noqa: E402

POSITIVE_SEEDS = [
    "红石中继器怎么调延迟", "刷怪笼怎么让怪物一直刷新", "附魔台最高能到多少级",
    "信标需要什么方块底座", "下界合金怎么升级钻石装备", "酿造台怎么酿治疗药水",
    "熔炉和烟熏炉有什么区别", "村民怎么繁殖", "活塞怎么推方块", "漏斗怎么连箱子",
    "冰霜行者附魔有什么用", "监守者怎么打", "循声守卫在哪个地形", "末影龙怎么打最快",
    "鞘翅怎么起飞", "潜影盒怎么染色", "蜜块和粘液块的区别", "红石比较器怎么读容器",
    "工业时代2怎么发电", "匠魂怎么造工具", "应用能源2的存储网络怎么搭",
    "植物魔法怎么自动产魔", "通用机械的裂变反应堆怎么做", "神秘时代怎么研究",
    "沉浸工程的电弧炉怎么用", "Complementary Reimagined 光影怎么安装",
    "BSL 光影怎么调亮度", "Iris 和 OptiFine 有什么区别", "什么配置能跑 SEUS 光影",
    "Better Leaves 资源包有什么用", "整合包 GTNH 怎么开局", "WorldEdit 怎么复制建筑",
    "服务器怎么开白名单", "命令方块怎么循环执行", "计分板怎么计击杀数",
    "数据包怎么加载", "红石时钟怎么做", "苦力怕怎么不炸房子", "溺尸会掉三叉戟吗",
    # 短小的"某生物/某物品怎么 X" + 英文专名（实测容易被判成非专业）
    "美西螈怎么驯服", "嗅探兽怎么繁殖", "骆驼怎么骑", "犰狳鳞甲怎么获得",
    "铜傀儡怎么造", "旋风人怎么打", "沼骸会掉什么", "蝾螈怎么变粉色",
    "JEI 怎么搜索物品", "REI 和 JEI 有什么区别", "AE2 的存储总线怎么用",
    "OptiFine 怎么装光影", "Complementary Reimagined 怎么调亮度",
    "SEUS 光影带不动怎么办", "BSL 光影的云怎么调", "Iris 光影怎么装",
    "WorldEdit 的 //copy 怎么用", "Create 模组的传动轴怎么连", "暮色森林怎么进",
    "红石火把怎么反向输出", "观察者怎么检测方块更新", "铁傀儡怎么刷",
]

NEGATIVE_SEEDS = [
    "你好", "今天天气怎么样", "你是谁", "讲个笑话", "我心情不好",
    "帮我写一段 Python 代码", "Java 的线程池怎么用", "MySQL 索引为什么失效",
    "React 的 useEffect 依赖怎么写", "怎么用 Docker 部署服务", "Linux 怎么查看端口占用",
    "Excel 怎么冻结首行", "Word 怎么加页码", "帮我改一下这段作文",
    "原神怎么快速升级", "王者荣耀什么英雄好上分", "英雄联盟怎么补刀",
    "我的世界是什么", "泰拉瑞亚里怎么打骷髅王", "星露谷物语怎么赚钱",
    "推荐一部电影", "明天要考试怎么办", "怎么减肥", "帮我写一封邮件",
    "PyTorch 怎么加载预训练模型", "Redis 和 MySQL 有什么区别", "怎么学英语",
    "股票怎么开户", "路由器怎么重置", "电脑开机很慢怎么办",
    # 别的游戏的"机制/操作"问法：和 Minecraft 问法最像，最容易误判，必须覆盖
    "塞尔达的盾反怎么练", "黑魂的弹反怎么练", "艾尔登法环的骨灰怎么升级",
    "泰拉瑞亚的肉山怎么打", "泰拉瑞亚怎么造房子", "怪物猎人的太刀怎么连招",
    "星露谷的温室怎么解锁", "LOL 的符文怎么配", "王者荣耀的出装怎么选",
    "原神的圣遗物怎么刷", "饥荒的猪人怎么驯服", "森林之子怎么造木屋",
    "文明6 怎么快速科技胜利", "群星怎么开局", "艾尔登法环的赐福怎么找",
]

POS_SPEC = """你是数据标注员，为 Minecraft 中文问答系统的"意图识别"分类器造训练样本。
请生成 {n} 条**领域专业问题**，全部是玩家会真实问的 Minecraft 相关问题：
可以是原版玩法（方块、物品、生物、机制、红石、命令、附魔、酿造、地狱/末地、村庄、 farming），
也可以是模组（工业时代2、匠魂、应用能源2、植物魔法、神秘时代、通用机械、沉浸工程、星辉魔法）、
光影/资源包（Iris、OptiFine、BSL、Complementary）、整合包、服务器与教程类问题。
要求：
- 每条 6–30 个字，口语化，像玩家在群里问；
- 不要编号，不要解释，不要重复；
- 只输出 JSON 数组：["问题1", "问题2", ...]"""

NEG_SPEC = """你是数据标注员，为 Minecraft 中文问答系统的"意图识别"分类器造负样本。
请生成 {n} 条**与 Minecraft 游戏无关**的用户输入，混合这些类型：
打招呼/闲聊（你好、你是谁、讲个笑话）、情绪表达（好烦、无聊）、
其他技术栈问题（Python、Java、MySQL、Redis、前端、Docker、Linux、Excel）、
其他游戏（原神、王者荣耀、LOL、泰拉瑞亚）、生活类问题（天气、考试、减肥）。
要求：
- 每条 2–25 个字，口语化；
- 尽量包含少量"看起来像技术问题但其实不是 Minecraft"的样本；
- 不要编号，不要解释，不要重复；
- 只输出 JSON 数组：["输入1", "输入2", ...]"""


def parse_list(text: str) -> list[str]:
    """从模型输出里抠出 JSON 数组（可能被 ```json 包着）。"""
    text = text.strip()
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return [str(x).strip() for x in data if str(x).strip()]


def generate(client: ChatClient, spec: str, seeds: list[str], total: int,
             per_call: int = 20, label: int = 1) -> list[str]:
    out: list[str] = list(seeds)
    errors = 0
    while len(out) < total and errors < 6:
        hint = "、".join(random.sample(seeds, min(6, len(seeds))))
        prompt = spec.format(n=per_call) + f"\n\n参考风格（不要照抄）：{hint}"
        try:
            result = client.chat([
                {"role": "system", "content": "你只输出 JSON 数组，不要任何解释。"},
                {"role": "user", "content": prompt},
            ], temperature=0.9, max_tokens=1200)
        except ChatError as exc:
            errors += 1
            print(f"生成失败（label={label}）：{exc}")
            continue
        batch = parse_list(result["text"])
        if not batch:
            errors += 1
            continue
        before = len(out)
        seen = set(out)
        for item in batch:
            if item in seen:
                continue
            if not (2 <= len(item) <= 40):
                continue
            seen.add(item)
            out.append(item)
        print(f"label={label}：本轮 +{len(out) - before}，累计 {len(out)}/{total}")
    return out[:total]


def merge_into(path: str, rows: list[dict]) -> tuple[int, int]:
    """把新样本并进已有文件（按 text 去重），返回 (原有, 新增)。"""
    existing: dict[str, dict] = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if obj.get("text"):
                    existing[obj["text"]] = obj
    before = len(existing)
    for row in rows:
        existing.setdefault(row["text"], row)
    merged = list(existing.values())
    random.shuffle(merged)
    with open(path, "w", encoding="utf-8") as fh:
        for row in merged:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return before, len(merged) - before


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成意图分类训练数据")
    parser.add_argument("--per-class", type=int, default=400)
    parser.add_argument("--out", default=os.path.join("data", "intent_train.jsonl"))
    parser.add_argument("--provider", default="deepseek")
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--seed", type=int, default=20261111)
    parser.add_argument("--only", choices=("both", "pos", "neg"), default="both",
                        help="只生成某一类（配合 --merge-into 做增量补数据）")
    parser.add_argument("--merge-into", default="",
                        help="把生成的样本并进这个已有文件（按文本去重），而不是覆盖 --out")
    args = parser.parse_args(argv)

    random.seed(args.seed)
    api_key = os.environ.get("DEEPSEEK_API_KEY", "") or os.environ.get("DASHSCOPE_API_KEY", "")
    if not api_key:
        print("缺少 DEEPSEEK_API_KEY")
        return 1
    client = ChatClient(provider=args.provider, api_key=api_key, model=args.model,
                        temperature=0.9, retries=3)

    positive: list[str] = []
    negative: list[str] = []
    if args.only in ("both", "pos"):
        positive = generate(client, POS_SPEC, POSITIVE_SEEDS, args.per_class, label=1)
    if args.only in ("both", "neg"):
        negative = generate(client, NEG_SPEC, NEGATIVE_SEEDS, args.per_class, label=0)

    rows = [{"text": t, "label": 1} for t in positive] + [{"text": t, "label": 0} for t in negative]
    random.shuffle(rows)

    if args.merge_into:
        before, added = merge_into(args.merge_into, rows)
        print(f"并入 {args.merge_into}：原有 {before} 条，新增 {added} 条")
        return 0

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"写出 {len(rows)} 条（专业 {len(positive)} / 非专业 {len(negative)}）→ {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
