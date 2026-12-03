# MC_RAG / 数据获取

Minecraft 语料抓取 + 正文清洗，产出**未切分**的统一 JSONL，供后续切分 / 向量化 / 检索阶段使用。

三个来源，覆盖不同内容：

| 来源 | 内容 | 语言 | 形态 |
| --- | --- | --- | --- |
| [中文 Minecraft Wiki](https://zh.minecraft.wiki) | 原版方块/物品/生物/机制/教程 | 中文 | 网页 HTML |
| [MC百科 mcmod.cn](https://www.mcmod.cn) | 模组、整合包、教程 | 中文 | 网页 HTML |
| [Modrinth](https://modrinth.com) | 光影包、资源包、整合包 | 英文 | 公开 API 的 Markdown 正文 |

本阶段只做「获取 + 清洗」，不做 chunking。

## 运行环境（唯一解释器）

**整条链路只用一个解释器**：conda 环境里的 Python **3.12**，它同时带 torch + CUDA，模型服务和问答服务都在这里跑。

```powershell
$py = 'D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe'
& $py -c "import sys, torch; print(sys.version.split()[0], torch.__version__, torch.cuda.is_available())"
# 3.12.14 2.5.1+cu121 True
```

下面的命令里 `$py` 都指这个路径；`scripts\start_stack.py` 默认也用它（用 `MC_RAG_PYTHON` 可覆盖）。

为什么统一到 3.12，而不是原来的 3.15：

- 代码一直是**纯标准库**（加 `from __future__ import annotations`），103 个模块在 3.12 下 `py_compile` 全过，没有 3.13+ 才有的语法；
- 3.15 只是当时 `PATH` 里的默认解释器，装第三方包还得靠临时目录，企业环境也不会用最新版；
- 现在一个环境里既有 torch（本地 bge-m3 / reranker / 意图分类），又能跑标准库服务，不用再记两个 `python`。

自检脚本（版本、torch、五个服务、Milvus 行数，一次看完）：

```powershell
& $py -X utf8 scripts\env_check.py
```

## 快速开始

```bash
# 1) 只枚举，看看能拿到哪些标题（sitemap 共 8226 条正文条目）
python scripts/crawl.py --dry-run --limit 30

# 2) 抓 50 条写入 data/output/documents.jsonl
#    sitemap 按标题字典序排列，--shuffle 用固定种子打乱，抽样更有代表性
python scripts/crawl.py --shuffle 42 --limit 50

# 3) 按分类定向抓（robots 禁止 ?pagefrom= 翻页，每个分类只有第一页约 200 条）
python scripts/crawl.py --source category --categories 方块,物品 --limit 30

# 4) 单页预览清洗效果（调试清洗规则用）
python scripts/preview.py 方块 --head 2000

# 5) 从标题文件补抓（一行一个标题）
python scripts/crawl.py --pages titles.txt

# 6) 质检产物
python scripts/qc.py --sample 2

# 7) 想要游戏玩法语料、不想要版本更新日志（版本页占 sitemap 很大比例）
python scripts/crawl.py --shuffle 7 --exclude-regex "^Java版\d|^基岩版\d|^[0-9]+\.[0-9]" --limit 200

# 8) 模组 / 教程 / 整合包（MC百科，务必单进程慢速，见下文「封禁」）
python scripts/crawl_mcmod.py --kind class --sort-by-id --delay 1.5 --out data\output_mcmod\c0

# 9) 光影 / 资源包（Modrinth API）
python scripts/crawl_modrinth.py --type shader --delay 0.3 --out data\output_modrinth

# 10) 合并所有来源
python scripts/merge_datasets.py
```

数据有了之后（切分 → 向量化 → 入库 → 检索 → 问答）：

```bash
python scripts/chunk_dataset.py                 # data/chunks.jsonl
python scripts/embed_chunks.py --workers 3      # data/vectors/*.f32（百炼 v4，需 embed key）
python scripts/build_fts.py                     # data/fts.sqlite3（词法兜底）
python scripts/import_milvus.py --db default --recreate
python scripts/ask.py "红石中继器怎么调延迟？"     # 端到端问答（需 LLM key）
```

不想调外部 embedding API 时，用本地模型（conda 里带 torch 的解释器）：

```powershell
$py = 'D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe'
& $py scripts\embed_local.py --restart --batch-size 96 --out-dir data\vectors_bgem3   # 75935 块约 27 分钟
& $py scripts\serve_local_embed.py                                                  # 8100，OpenAI 兼容
& $py scripts\serve_local_rerank.py                                                 # 8101，DashScope 风格
& $py scripts\serve_local_intent.py                                                 # 8102，意图分类

# 之后主工程只需指向本地服务
python scripts\ask.py "Iris 和 OptiFine 有什么区别" --intent-gate `
  --collection mc_chunks_bgem3 --embed-base-url http://127.0.0.1:8100/v1 `
  --embed-model bge-m3 --embed-key local
```

只依赖 Python 标准库（3.10+），不需要 `requests` / `bs4`；本地模型那几个服务单独跑在 conda 环境里。

## 目录结构

```
MC_RAG/
├── config.ini              # 站点、抓取范围、清洗规则
├── base/
│   ├── config.py           # 配置读取：环境变量 > config.ini > 内置默认
│   └── logger.py           # 控制台 + 文件日志
├── acquire/
│   ├── dom.py              # 标准库 html.parser 自建的极简 DOM
│   ├── http.py             # 限速 / 重试 / gzip / robots 校验 / 原始 HTML 缓存
│   ├── wiki.py             # /w/<标题> 适配，抽 revision、分类等元数据
│   ├── enumerate.py        # 枚举：SitemapWalker（默认）+ CategoryWalker（按分类）
│   ├── html_cleaner.py     # 正文定位 + 剪枝 + 块级渲染成纯文本（清洗器基类）
│   ├── mcmod.py            # MC百科适配：McmodSite + McmodCleaner（模组/教程/整合包/物品）
│   ├── modrinth.py         # Modrinth API 适配：ModrinthSite + MarkdownCleaner
│   ├── markdown.py         # Markdown → 纯文本（去图片/徽章/HTML/iframe）
│   ├── models.py           # DocumentRecord / FailureRecord
│   └── pipeline.py         # 抓取流水线：清洗 → 过滤 → JSONL → 断点状态
├── chunk/splitter.py       # 按标题层级 + 长度切块，短块回并、块尾重叠
├── embed/client.py         # OpenAI 兼容 embeddings 客户端（批量 / 重试 / 并发）
├── retrieve/
│   ├── fts.py              # sqlite FTS5 trigram 词法检索 + 标题命中优先
│   ├── vector.py           # 本地向量矩阵（array("f")）暴力余弦
│   ├── hybrid.py           # 两路 RRF 融合 + 标题/关键词加分
│   └── pipeline.py         # 生产形态检索：Milvus + FTS → 融合 → 按文档去重 → 可选重排
├── rerank/client.py        # 重排：DashScope gte-rerank / 本地 bge-reranker / LLM listwise
├── store/
│   ├── milvus.py           # Milvus 2.x REST 客户端（无 pymilvus）
│   ├── qdrant.py           # Qdrant REST 客户端（备选，未启用）
│   └── redis.py            # 手写 RESP2 客户端（无 redis-py）
├── llm/
│   ├── chat.py             # OpenAI 兼容 /chat/completions（DeepSeek / 百炼）
│   └── intent.py           # 意图分类客户端 + Minecraft 领域词表兜底
├── models/                 # 本地模型（bge-m3 / bge-reranker-large / bert-base-chinese / 微调产物）
└── scripts/
    ├── crawl.py            # Wiki 批量抓取 CLI
    ├── crawl_mcmod.py      # MC百科批量抓取 CLI（分片 + 教程列表分页 + 封禁中止）
    ├── crawl_modrinth.py   # Modrinth 批量抓取 CLI（光影/资源包/整合包）
    ├── enumerate_mcmod_items.py  # 物品页枚举（列表页 → /item/<id>.html）
    ├── mcmod_watch.py      # 探测 MC百科解封，解封后自动单线程续爬
    ├── merge_datasets.py   # 合并多来源 JSONL，双重去重 + 统计
    ├── rebuild_all.py      # 一键重建：merge → chunk → embed → FTS → Milvus → MySQL → eval
    ├── chunk_dataset.py    # 切分 CLI（→ chunks.jsonl）
    ├── embed_chunks.py     # 云端向量化 CLI（并发 + 断点续跑）
    ├── embed_local.py      # 本地 bge-m3 向量化（torch/transformers，产物格式一致）
    ├── embed_watch.py      # 探测额度恢复后自动开跑
    ├── serve_local_embed.py   # 本地 embeddings HTTP 服务（OpenAI 兼容，8100）
    ├── serve_local_rerank.py  # 本地重排 HTTP 服务（DashScope 风格，8101）
    ├── serve_local_intent.py  # 意图分类 HTTP 服务（8102）
    ├── gen_intent_data.py  # 用 LLM 造意图分类训练数据
    ├── train_intent.py     # 微调 bert-base-chinese 二分类
    ├── eval_intent.py      # 意图门的业务口径检查
    ├── build_fts.py        # 建 sqlite FTS5 索引
    ├── build_parents.py    # 建父块索引（子块 → 整节，供父块回填）
    ├── import_milvus.py    # 向量导入 Milvus
    ├── export_mysql.py     # 导出 MySQL 种子 SQL
    ├── search.py           # 检索 CLI（vector / fts / hybrid）
    ├── search_fts.py       # 纯词法检索 CLI
    ├── ask.py              # 端到端问答 CLI（意图门 + 检索 + 生成 + 引用）
    ├── eval_retrieval.py   # 召回评测（fts/local/milvus/hybrid/pipeline）
    ├── eval_answers.py     # 答案级评测（生成 + LLM 裁判 + 引用命中）
    ├── preview.py          # 单页预览 CLI
    └── qc.py               # 产物质检 CLI
```

## 抓取策略（为什么不用 API）

该站 `robots.txt` 的实际规则决定了整条路线：

| robots 规则 | 影响 |
| --- | --- |
| `Disallow: /*api.php`、`/*?action=` | 不能走 MediaWiki API，也不要用 `Special:AllPages` |
| `Disallow: /*?pagefrom=`、`?pageuntil=` | 分类页**不能翻页**，每个分类只能拿第一页约 200 条 |
| `Disallow: /w/File:`、`/w/Special:`、`/w/Draft:`、`/w/User:`、`/w/Bucket:` | 跳过这些命名空间 |
| `Sitemap: /images/sitemaps/index.xml` | **正解**：站点自己公布了 sitemap |

所以：

- **枚举（默认 `--source sitemap`）**：读 `images/sitemaps/index.xml`，按命名空间取
  `NS_0-0.xml`（正文 8226 条）与 `NS_9998-0.xml`（教程 452 条），共 **8677 个标题**。
  完整、稳定、robots 明确允许。`--dry-run` 可以把整份标题清单导出来：
  `python scripts/crawl.py --dry-run --limit 999999 > data/output/titles_zh.txt`。
- **枚举（`--source category`）**：`/w/Category:<分类>` 的 `#mw-subcategories` 做 BFS、
  `#mw-pages` 取条目。只用于定向抓某个主题；分页被 robots 禁止，拿不全。
- **抓取**：只请求 `/w/<标题>` 这类 robots 允许的正常页面。
- **并行**：Wiki 全量 8677 条单进程约 5 小时，可以用 `--shard i/3` 起 3 个进程分片抓，
  互不重叠；先把 `data/output/_state.json` 复制到各分片目录，已完成条目会自动跳过：
  ```bash
  python scripts/crawl.py --out data\output_s0 --shard 0/3 --delay 0.8
  python scripts/crawl.py --out data\output_s1 --shard 1/3 --delay 0.8
  python scripts/crawl.py --out data\output_s2 --shard 2/3 --delay 0.8
  ```
- **礼貌**：默认 1 秒间隔、可识别 UA、429/5xx 指数退避并尊重 `Retry-After`。

抓取范围由 `config.ini` 的 `[acquire]` 控制：

| 键 | 含义 |
| --- | --- |
| `allow_namespaces` | 接受哪些命名空间。`0` = 正文，`9998` = Tutorial（该站自定义编号，Dungeons=10000、Legends=10006 默认不要） |
| `seed_categories` | `--source category` 的种子分类，逗号分隔，不带 `Category:` 前缀 |
| `max_depth` | 子分类展开深度，0 = 只抓种子分类下条目 |
| `max_categories` | 最多访问多少个分类 |
| `max_pages` | 枚举阶段最多取多少标题（可在命令行覆盖） |
| `min_char` | 清洗后正文少于该字数直接丢弃 |
| `save_raw` | 是否把原始 HTML 缓存到 `data/raw/`（便于离线复现） |
| `resume` | 断点续爬，已成功的条目标题会记在 `_state.json` |

## 来源二：MC百科（模组 / 教程 / 整合包）

Minecraft Wiki 只写原版内容，模组、光影、整合包这类「附加内容」得换站点。MC百科
`www.mcmod.cn` 是中文圈资料最全的，且 robots.txt 很宽松（只禁各种 `/add`、`/edit`
编辑入口），页面服务端渲染、无需登录。

枚举：

- `/sitemap.xml` → `sitemap1.xml` + `sitemap2.xml`，共 **46313** 条：
  `/class/<id>.html` 32199（模组）、`/item/<id>.html` 12593（物品）、`/modpack/<id>.html` 1521。
- 教程不在 sitemap 里，要翻列表页 `/post?page=1..335`（约 **6701** 条 `/post/<id>.html`）。

四种页面结构（`acquire/mcmod.py` 的 `McmodCleaner` 按 kind 分派根节点）：

| kind | 正文根 | 说明 |
| --- | --- | --- |
| `class` | 第二个 `.class-menu-main` 里的 `li.common-text` | 第一个是「物品/方块(615条)」索引，不是正文；`.class-info` 元数据当标签 |
| `post` | `.post-content` > `.text` | 没有 `<h1>/<h2>`，小标题是 `<p><strong>…</strong></p>`，按「短、无标点、有 strong」识别 |
| `modpack` | 第一个 `.common-text` | 标题在 `.class-title` |
| `item` | `.common-text.item-content` | 物品页偏薄（约 1 千字） |

标题只能从 `<title>` 拆：去掉 `" - MC百科|最大的Minecraft中文MOD百科"`，`post`/`item`
再 `rpartition(" - ")` 拆出所属模组当标签。

### 被封禁事件（重要教训）

2026-11-07 11:24，用 **4 个并发进程**（3 个分片抓 class + 1 个抓 post/modpack，每个约 2.5 请求/秒合计）
跑了约 10 分钟后，本机 IP 被防火墙封了。特征是：**返回 HTTP 200，但正文只有 373 字节的
「你已被系统封禁」页面**，所以脚本不报错，只是把后面所有页面当成空正文静默跳过——累计只写入 671 条。

对策：

- 单进程、`--delay 1.5`，不要并发分片；
- `scripts/mcmod_watch.py` 每 30 分钟用 1 个请求探测，解封后自动合并断点并以单线程续爬：
  ```bash
  python scripts/mcmod_watch.py --interval 1800 --delay 1.5
  ```
- 封禁页给了申诉邮箱 `admin@mcmod.cn`；这类防火墙封禁多数数小时内自动解除。

## 来源三：Modrinth（光影 / 资源包）

光影和资源包没有合适的 wiki，用 Modrinth 公开 API（`api.modrinth.com`，无需 key，
限额 300 请求/分钟）最省事：`/v2/search?facets=[["project_type:shader"]]` 分页列出项目，
再取 `/v2/project/<id>`，其 `body` 字段就是 Markdown 介绍（含特性、安装步骤）。

| project_type | 数量 | 本项目默认 |
| --- | --- | --- |
| `shader`（光影） | 1093 | 全抓 |
| `resourcepack`（资源包） | 38136 | 抓前 1200（按相关度） |
| `modpack` | 19209 | 暂不抓（MC百科有中文整合包） |
| `mod` | 78228 | 暂不抓（正文偏薄，且英文） |

`acquire/markdown.py` 负责把 Markdown 洗成纯文本：删图片/徽章/HTML/iframe，链接留文字，
保留 `#` 标题。`MarkdownCleaner` 与 `HtmlCleaner` 接口一致，因此复用同一条流水线。

## 合并多来源

```bash
python scripts/merge_datasets.py
```

读取 `data/output`、`data/output_s0..s2`（wiki 三个分片）、`data/output_mcmod/s0..s2` 与 `c0/c1`、
`data/output_modrinth`、`data/output_modrinth_rp`，按 `doc_id` 与 `content_sha256` 双重去重，输出
`data/dataset.jsonl` 与 `data/dataset_stats.json`（各来源条数/字数、`doc_type` 分布）。

## 已抓到的数据（2026-11-08 12:30 完成）

数据获取阶段已全部结束。最终产物 `data\dataset.jsonl`：**19172 条 / 4493.3 万字 / 94.3 MB**，
`data\dataset_stats.json` 记录同样的统计。

| 来源 | 条数 | 字数 | 覆盖情况 |
| --- | --- | --- | --- |
| Wiki（`data/output` + `output_s0..s2`） | 8257 | 2768.5 万 | 8677 个标题里的 8257，未覆盖 419 条（多为过短页/重复重定向） |
| MC百科 模组（`output_mcmod/c0`） | 4074 | 178.0 万 | `/class/<id>` 按 id 顺序前 3000 个模组 + 早期分片补量 |
| MC百科 教程 + 整合包（`output_mcmod/c1`） | 4616 | 1227.0 万 | 教程 3500 条（列表共 5180 条，1678 条正文 <120 字被跳过）+ 整合包 1116 条 |
| Modrinth 光影（`output_modrinth`） | 1084 | 179.9 万 | 全量（站点共 1093） |
| Modrinth 资源包（`output_modrinth_rp`） | 1141 | 140.0 万 | 按相关度前 1200 |
| **合并 `data/dataset.jsonl`** | **19172** | **4493.3 万** | 双去重丢弃 doc_id 691、内容哈希 11 |

`doc_type` 分布：wiki 8257、mod 4074、tutorial 3500、modpack 1116、resourcepack 1141、shader 1084。
字数分布：最小 80、中位 735、平均 2343、最大 191682。分类标签覆盖 2369 个
（Top：客户端 2187、道具 1585、Java版独有信息 1373、iris 997）。

`data/output/titles_zh.txt` 是 wiki 的完整标题清单（8677 条），可用 `--pages` 精确指定要抓哪些。

质检（`python scripts/qc.py --input data\dataset.jsonl --sample 0`，日志 `logs/qc_check.log`）：
重复 doc_id 0、重复正文哈希 0、缺字段 0、空表格行 0、连续分隔符 5 条 48 次。
两类"命中"经逐条归因后**判定为正常内容，不做处理**：

- **HTML 残留 933 条 / 12912 次**：`<minecraft:iron_ingot>`（136 次）、`<minecraft:dirt>`、`<liquid:water>`、
  `<ore:ingotIron>`、`<target>`、`<player: target>`、`<position: x y z>` 等，全是 Minecraft 合成配方
  JSON 与命令/NBT 语法原文；按类型分布 wiki 5919 / tutorial 6602 / mod 386 / modpack 5。删掉会破坏数据。
- **`[1]` 类引用角标 92 条 / 551 次**（tutorial 449、wiki 55、mod 27、resourcepack 13、modpack 7）：
  mcmod 教程的脚注标记与 wiki 少量未清干净的引用角标。占总字数 4493 万的百万分之一级别，
  且正则清理有误伤 NBT/JSON 中 `[0]` 的风险，故保留。

## 输出格式

`documents.jsonl`，一行一个条目（一篇文档），UTF-8：

```json
{
  "doc_id": "mcwiki:方块",
  "site": "zh.minecraft.wiki",
  "lang": "zh",
  "doc_type": "wiki",
  "title": "方块",
  "url": "https://zh.minecraft.wiki/w/%E6%96%B9%E5%9D%97",
  "revision_id": 1530527,
  "article_id": 10550,
  "categories": ["Java版独有信息", "基岩版独有信息"],
  "headings": ["行为", "方块物品", "方块高度"],
  "text": "方块（Block）是Minecraft世界里最基本的组成单位。\n## 行为\n...",
  "char_count": 33573,
  "table_count": 3,
  "fetched_at": "2026-11-07T02:22:00+00:00",
  "content_sha256": "..."
}
```

- `doc_id` 前缀区分来源：`mcwiki:<标题>`、`mcmod:class:<id>`、`modrinth:shader:<slug>`。
- `doc_type` 取值：`wiki` / `mod` / `item` / `modpack` / `tutorial` / `shader` / `resourcepack`，
  便于后续按类型过滤或做混合检索。
- `text` 里的标题用 Markdown 的 `#` 标记（`## 行为`），列表用 `- `，表格行用 `单元格 | 单元格`。
  后续切分可以直接按标题切，不必再解析 HTML。
- `headings` 与 `text` 中的标题行严格一致（空栏目会被删掉）。
- 同一次运行内按 `content_sha256` 去重；`revision_id` 便于增量更新时判断是否变化。
- MC百科与 Modrinth 没有 revision 概念，`revision_id` / `article_id` 分别为 `None` / 数字 id。
- 另有 `failures.jsonl` 记录失败的标题与原因，可直接改造成 `--pages` 输入重试。

## 第二阶段：切分与向量化（已完成）

切分、向量化、入库、评测全部跑完：19172 篇 → 74676 块 → 74676 条 1024 维向量（291.7 MB，
72.2 分钟、2436 万 tokens），已导入 Milvus 并完成四组后端对比评测。

```bash
# 11) 切分：约 6 秒跑完 19172 篇 → 74676 块
python scripts/chunk_dataset.py --max-chars 1000 --min-chars 300 --overlap 100

# 12) 看看实际喂给模型的文本（不联网）
python scripts/embed_chunks.py --dry-run

# 13) 起一个假 embeddings 服务，验证管道（无需 key）
python scripts/mock_embed_server.py --port 8765
python scripts/embed_chunks.py --base-url http://127.0.0.1:8765/v1 --model mock-embed --limit 200 --out-dir data\vectors_mock

# 14) 正式向量化（阿里百炼 text-embedding-v4；实测并发 3、每批 10 条约 1450 块/分钟）
set MC_RAG_EMBED_KEY=sk-xxx
python scripts/embed_chunks.py --model text-embedding-v4 --batch-size 10 --workers 3

# 14b) 额度还没到账时，挂一个守候进程：探通就自动开跑（每 2 分钟探一次）
python scripts/embed_watch.py --interval 120 --workers 3 --batch-size 10

# 15) 不接向量库时先暴力检索，抽查召回
python scripts/search_local.py "红石中继器怎么延迟信号" --top 5
```

**切分策略**（`chunk/splitter.py`）：

1. 先按 Markdown 标题（`## `）分段，每块记录完整标题路径 `heading_path`（如 `["Java版", "方块外观历史"]`）；
2. 段内按行/句填充，连续表格行、连续列表项不拆散；超长块按 `。！？；` 二次切；
3. 相邻块保留 100 字重叠（从上一块尾部按句边界截取）；
4. 过短的块（<300 字）尽量并回上一块，只含标题的空块直接丢掉。

`data\chunks.jsonl` 每行一个 chunk：

```json
{
  "chunk_id": "mcwiki:方块::0003",
  "doc_id": "mcwiki:方块",
  "doc_type": "wiki",
  "title": "方块",
  "heading_path": ["方块列表"],
  "heading_text": "方块列表",
  "text": "方块列表\n……",
  "char_count": 587,
  "chunk_index": 3,
  "doc_chars": 33591,
  "content_sha256": "…"
}
```

当前切分结果（`data\chunk_stats.json`）：**74676 块 / 4055.8 万字**，平均 543 字，
中位 458，P90 979，最大 1250；按类型 wiki 43274、tutorial 18810、mod 5393、
shader 3128、resourcepack 2288、modpack 1821；跨文档正文完全相同的块丢弃 5439 个。

向量文件格式（`data\vectors\`）：`vectors.f32` 行主序 float32、`ids.jsonl` 同序清单、
`embed_state.json` 记录已完成的块数/维度/模型，支持断点续跑。
1024 维下全量约 306 MB（float32），选型与部署建议见 [docs/vector-store.md](docs/vector-store.md)。

### 没有额度时的词法兜底（已跑通）

标准库 `sqlite3` 的 FTS5 支持 `tokenize='trigram'`，中文不需要分词就能检索：

```bash
python scripts/build_fts.py                 # 74676 块 → data/fts.sqlite3（320 MB，28 秒）
python scripts/search_fts.py "红石中继器" --top 5
python scripts/eval_retrieval.py --backend fts --top 10
```

16 条评测问题的基线：**Recall@1 12.5%、Recall@3/5/10 43.8%、MRR 0.271**——够做关键词兜底，
但理解不了"怎么让刷怪笼持续刷怪"这类改写问法，这正是要上向量检索的原因。

### 混合检索（向量 + 词法 RRF）

```bash
python scripts/search.py "怎么让刷怪笼一直刷怪"                 # 默认 hybrid
python scripts/search.py "红石中继器" --mode fts --top 5        # 只走词法
python scripts/search.py "光影怎么装" --doc-type shader --group-doc
python scripts/eval_retrieval.py --backend hybrid --top 10
```

`retrieve/hybrid.py` 用 RRF 融合两路排名（`score = Σ 1/(60+rank)`），并给"标题等于问题 /
问题以标题开头"的命中加一点分——否则「红石中继器/DV」这种衍生页会因为两路都沾边而压过正主。

> 全量索引（74676 块）实测，**64 条问题的文档级指标**（`scripts/build_eval_set.py` 扩集后）：
>
> | 后端 | R@1 | R@3 | R@5 | R@10 | MRR |
> | --- | --- | --- | --- | --- | --- |
> | fts 纯词法 | 50.0% | 79.7% | 84.4% | 90.6% | 0.630 |
> | 纯向量（本地暴力） | 32.8% | 53.1% | 62.5% | 75.0% | 0.456 |
> | 纯向量（Milvus） | 32.8% | 56.2% | 70.3% | 81.2% | 0.480 |
> | hybrid（本地向量 + FTS） | **62.5%** | 79.7% | 82.8% | 90.6% | **0.718** |
> | **milvus-hybrid（Milvus + FTS）** | 57.8% | **84.4%** | **87.5%** | **93.8%** | 0.713 |
>
> 扩集前只有 16 条、且都是"标题就是答案词"的短问题，数字虚高（milvus-hybrid 68.8%/100%）。
> 64 条里混进了大量"怎么做/有什么用"的机制题，纯向量明显吃力（R@1 33%），
> 词法反而因为页面标题就是术语而表现稳定——**融合仍然是唯一能同时拿到高 R@1 和高 R@10 的路线**。
>
> 模组类 10 条按**主题**判定（`expected_doc_ids`）：模组主页正文只有一两千字，
> 真正回答问题的往往是该模组的教程，所以"该主页 + 任意同族教程"都算命中；
> 不收同族子模组（"匠魂扩充"这类），否则指标会灌水。
> 剩下 4 条未命中：`矿车怎么加速`（给「矿车」而非「动力铁轨」，答案其实在矿车页）、
> `通用机械的裂变反应堆怎么做`（给的是中文命名、标题里没有"Mekanism"的教程）、
> `WorldEdit 怎么复制一片建筑`（给同类 WorldEdit 教程而非指定那篇）、
> `Iris 和 OptiFine 有什么区别`（给 `mcmod:class` 的 Iris 相关页而非 wiki 的「光影」）。

### 换成本地 bge-m3 向量（不再依赖外部 embedding API）

云上额度见底后，向量化整体改成本地跑——模型来自 edu_rag 的 `models/bge-m3`（1024 维，CLS pooling），
在本机 RTX 4060 上用 conda 的 torch 环境跑：

```powershell
$py = 'D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe'
& $py scripts\embed_local.py --restart --batch-size 96 --out-dir data\vectors_bgem3
& $py scripts\serve_local_embed.py           # 8100：OpenAI 兼容 /v1/embeddings
& $py scripts\serve_local_rerank.py          # 8101：DashScope 风格 /rerank
$py scripts\import_milvus.py --vectors data\vectors_bgem3\vectors.f32 --ids data\vectors_bgem3\ids.jsonl --collection mc_chunks_bgem3 --recreate
```

- 产出契约与云端脚本完全一致（`vectors.f32` / `ids.jsonl` / `embed_state.json`），所以 `eval_retrieval.py`、`ask.py`
  一行都不用改——只要 `--embed-base-url http://127.0.0.1:8100/v1 --embed-model bge-m3 --embed-key local`。
- 实测：**75935 块 / 27 分钟 / 45.6 块每秒 / 显存 1.1 GB**（batch 96；batch 32 是 34.5 块/秒）。
- Milvus 新集合 `mc_chunks_bgem3` 导入 75935 行用 149.8 秒（约 500 行/秒）。

同一套 64 条评测（换成含物品页的新语料，75935 块）：

| 后端 | R@1 | R@3 | R@5 | R@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| pipeline（bge-m3 + FTS，不重排） | 57.8% | 78.1% | 85.9% | 93.8% | 0.698 |
| pipeline + 本地 bge-reranker-large（blend 0.4） | 53.1% | 71.9% | **87.5%** | **95.3%** | 0.647 |

和百炼 v4 那组（62.5/79.7/82.8/90.6/0.718）比，头部略低、尾部略高，但块数不同（74676 → 75935）不能直接比。
真正稳定的结论是：**融合永远是收益最大的一步，重排只是把命中往后摊开**。

### 重排（rerank）：跑通了，但这套数据上没有收益

```bash
# 默认不重排（--rerank-pool 0）；要试就：
python scripts/eval_retrieval.py --backend pipeline --rerank-pool 15 \
    --rerank-provider llm --rerank-model deepseek-chat --rerank-blend 0.4
python scripts/ask.py "刷怪笼怎么让怪物一直刷" --rerank-pool 15 --rerank-provider llm
```

两条实现都在 `rerank/client.py`：

- `DashScopeReranker`：调 `gte-rerank-v2`（cross-encoder，标准用法），返回 `index + relevance_score`；
- `LocalReranker`：调 `scripts/serve_local_rerank.py`（bge-reranker-large，本地 GPU，默认 8101）；
- `LLMReranker`：一次请求把 20 个候选按相关性排成 JSON 数组（listwise），复用对话模型的 key。

`--rerank-provider` 默认 `local`（本地服务没起就显式报错，不会悄悄退回不重排）。

`retrieve/pipeline.py` 里做了三件事：**先按文档去重再重排**（直接拿前 30 个块去排往往只覆盖七八篇文档）、
**只重排前 N 篇代表块**（控制成本）、**重排名次与原 RRF 名次加权**（`--rerank-blend`）。

64 条问题上的扫描（`--rerank-pool 15`、DeepSeek listwise、每候选 700 字）：

| rerank-blend | R@1 | R@3 | R@5 | R@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| 不重排（基线） | 60.9% | **82.8%** | 84.4% | 90.6% | **0.713** |
| 0.25 | 60.9% | 79.7% | **87.5%** | 89.1% | 0.694 |
| **0.4** | **64.1%** | 75.0% | **87.5%** | 89.1% | 0.712 |
| 0.5 | 54.7% | 71.9% | 85.9% | **90.6%** | 0.657 |
| 0.6 | 39.1% | 73.4% | 81.2% | 90.6% | 0.565 |

结论：**只有 blend 0.4 拿到 +3.2pp 的 R@1，代价是 R@3 掉 7.8pp**，@5 的 +3pp 也在噪声范围。
换句话说这套语料上"文档级 R@1"和"重排模型认为最相关的块"并不是一回事——
重排模型偏爱写满操作步骤的教程段落，而指标要求的是"页面本身对"。
所以**默认关闭**（`--rerank-pool 0`），代码留着，换更强的 cross-encoder（或充值后的 `gte-rerank`）
再用同一套脚本复测即可。`gte-rerank` 这条路当前卡在 `AllocationQuota.FreeTierOnly`（免费额度用光）。




### 端到端问答（检索 → 生成 → 引用）

```bash
python scripts/ask.py "红石中继器怎么调延迟？"                  # 默认 DeepSeek
python scripts/ask.py "工业时代2 怎么做电力存储" --doc-type mod --top 6
python scripts/ask.py "光影要什么配置" --provider dashscope --model qwen-plus
python scripts/ask.py --interactive                            # 连续提问
python scripts/ask.py "……" --dry-run --show-context            # 只看检索和提示词，不花钱
python scripts/ask.py "你好" --intent-gate                      # 先过意图分类，闲聊不走检索
```

`scripts/ask.py` 是整条链路的生产形态：Milvus 出稠密一路 + sqlite FTS 出词法一路 → RRF 融合 →
同一文档最多取 2 块（避免一篇占满上下文）→ 正文从 `data/fts.sqlite3` 的 `chunks` 表补齐 →
拼成 `[1] … [n]` 的片段表 → 调 OpenAI 兼容的 `/chat/completions` 生成，
最后把答案里的 `[n]` 还原成标题 + 链接，并列出"没用到的片段编号"。

- 生成默认 `deepseek-chat`（读 `DEEPSEEK_API_KEY`）；`--provider dashscope` 可切到百炼的
  `qwen-plus`（读 `DASHSCOPE_API_KEY`）。两个都是 OpenAI 兼容接口，换供应商只改一行。
- system prompt 强制"只依据片段、必须标注 `[n]`、片段不足就直说"，实测问一个库里没有的问题
  （某个光影的硬件要求）会老实回答"现有资料不足以回答"，而不是编。
- Redis 会缓存检索结果（key 含问题 + 参数，TTL 600 秒），`--no-cache` 可关；Redis 连不上就静默跳过。
- 上下文预算：单块最多 1200 字（`--max-chunk-chars`）、整段最多 9000 字（`--max-context-chars`）；
  实测一问约 3000–4000 字上下文、1500 输出上限，qwen-plus 一次几厘钱。

### 答案级评测（P0：生成 + LLM 裁判，已跑通）

检索评测只回答"正确文档有没有进 Top-K"。真正想知道的是"答案对不对、引用准不准"，
所以加了 `scripts/eval_answers.py`：拿 `data/eval_queries.jsonl` 的问题跑完整链路（检索 → 生成），
再让 DeepSeek 当裁判，只对着检索到的片段判三件事：

| 指标 | 含义 |
| --- | --- |
| `citation_hit_rate` | 被引用的文档里有没有标注的标准答案（最硬的指标） |
| `citation_ok_rate` | 答案里的 `[n]` 有没有指向真正支撑该结论的片段 |
| `supported_rate` | 答案的关键结论能否在片段里找到依据（有没有编） |
| `answered_rate` | 有没有正面回答（如实说"资料不足"也算，避免逼模型瞎编） |
| `avg_context_chars` / `avg_tokens` | 成本侧：上下文与 token 消耗 |

```powershell
$py scripts\eval_answers.py --limit 24          # 抽样，省钱
$py scripts\eval_answers.py --limit 64 --out logs\eval_ans_full64.json
$py scripts\eval_answers.py --limit 64 --answers-only   # 只生成，不裁判
```

64 条实测（DeepSeek 生成 + DeepSeek 裁判）：**citation_hit 73.4%、answered 100%、supported 100%、
citation_ok 100%**，平均上下文 2377 字、1876 tokens、检索 0.36 秒、生成 2.4 秒；
另有 **23/64 条**回答是"资料不足"（多是"X 一共有多少种/版本差异"这类横向聚合问题，单片段的 wiki 正文本来就答不了）。

注意 `supported` / `citation_ok` 两个指标**会饱和到 100%**：模型严格按片段作答、按片段标号，
裁判看到的又是同一批片段，很难判负。当前真正有区分度的是 `citation_hit_rate`（检索层）
和"资料不足"占比（数据覆盖层）。想要更细的答案质量，得引入人工标注的参考答案或成对比较。

### 父块回填（P0）：实现了，但这套语料上没有收益

参考模板的"子块找父块"是给 PDF 用的——PDF 按固定字数切，子块常常半句话起头，必须回填父块才读得通。
我们的切分器是**按小节打包**的（同一 `heading_path` 的子块拼到 1000 字），所以父块天然就约等于子块：

```powershell
$py scripts\build_parents.py      # 75935 子块 → 57573 父块，data\parents.sqlite3（107.6 MB）
```

父块字数 p50 412 / p90 1231 / 上限 3000，平均只比子块大 12%。实现放在
`retrieve/pipeline.py` 的 `expand_parents()`（命中块 → 整节，按父块去重、命中处取窗口），
`ask.py --parent-expand` 可开，**默认关闭**。

A/B（64 条、同一套检索、只改是否回填）：

| 配置 | citation_hit | 资料不足占比 | 平均上下文 | 平均 tokens |
| --- | --- | --- | --- | --- |
| 子块（默认） | **73.4%** | **23/64** | 2377 字 | 1876 |
| 父块回填 | 68.8% | 31/64 | 2517 字 | 1969 |

回填后引用命中掉 4.6pp、"资料不足"多了 8 条：父块去重会把同一个小节的两个命中并成一个，
片段变少了反而更容易丢线索；多出来的那 140 字又都是同一节里的冗余内容。
**结论：保持默认关闭**，父块索引留着——等以后接入 PDF/论文这类长文档切分时它才有用武之地。

### 查询改写（HyDE / 子查询 / 回溯）：也是抬尾部、压头部

参考模板在检索前会先"想一下"：直接问、HyDE（先让模型写一段假设答案再用它检索）、子查询（拆成 2–3 个
子问题分别检索）、回溯（把具体问题抽象成上位概念）。实现在 `retrieve/query.py`，`ask.py --strategy` 可切：

```powershell
$py scripts\ask.py "工业时代2 的核反应堆怎么发电" --strategy subquery
$py scripts\eval_retrieval.py --backend pipeline --strategy hyde --top 10
```

64 条评测（milvus `mc_chunks_bgem3` + 本地 bge-m3 + FTS）：

| 策略 | R@1 | R@3 | R@5 | R@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| direct（默认） | **57.8%** | 78.1% | 85.9% | 93.8% | **0.698** |
| hyde（w=0.8） | 53.1% | 75.0% | 81.2% | 92.2% | 0.651 |
| subquery（w=0.8） | 53.1% | **82.8%** | **87.5%** | 93.8% | 0.673 |
| backtrack（w=0.7） | 50.0% | 73.4% | 85.9% | 90.6% | 0.641 |
| subquery（w=0.4） | 51.6% | 78.1% | 85.9% | 90.6% | 0.646 |

subquery 能把 R@3 抬 4.7pp、R@5 抬 1.6pp，但 R@1 掉 4.7pp、MRR 掉 0.025；把权重从 0.8 降到 0.4
**头部没救回来、尾部也一起丢了**。原因是 RRF 只看名次、对"多路都沾边"的文档过度奖励：

```
原问题 rank-1：        1/(60+1) = 0.0164
某文档 原问题 rank-5 + 子问题 rank-1：1/(60+5) + 0.8/(60+1) = 0.0285  ← 反超
```

答案级评测同样印证：`--strategy subquery` 的 citation_hit **70.3%**（默认 73.4%）、"资料不足" 19/64
（默认 23/64）、平均 1872 tokens，检索耗时从 355ms 涨到 2812ms。**结论：默认 `direct`**，
subquery 留给"宁可多召回、不在乎头部"的场景手动开。



### 稀疏向量（bge-m3 的 WET 那一半）：检索加分，答案反而减分

参考模板用 bge-m3 的**稠密 + 稀疏**双路召回，我们之前一直用 FTS5 trigram 顶着词法那一路。
补上真正的稀疏向量后（`scripts/embed_sparse.py` 导出倒排表，`retrieve/sparse.py` 查询）：

```powershell
$py = 'D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe'

# 1) 建索引：75935 块 → 543 万条 postings，data\sparse.sqlite3（596 MB），约 28 分钟
& $py scripts\embed_sparse.py --batch-size 96 --max-len 384 --restart

# 2) 起服务（CPU，端口 8103；GPU 上再塞一份 bge-m3 会 OOM）
& $py scripts\serve_local_sparse.py --port 8103 --device cpu

# 3) 检索时加上第三路
$py scripts\ask.py "红石中继器怎么调延迟" --use-sparse
```

64 条评测（权重扫描，direct 基线 + 向量/FTS/稀疏三路 RRF）：

| sparse 权重 | R@1 | R@3 | R@5 | R@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| 关闭（基线） | 57.8% | 78.1% | 85.9% | 93.8% | 0.698 |
| 0.5 | 64.1% | 76.6% | 90.6% | 95.3% | 0.731 |
| 0.6 | 64.1% | 78.1% | 90.6% | 95.3% | 0.728 |
| **0.8** | **64.1%** | **78.1%** | **90.6%** | **95.3%** | **0.733** |
| 1.0 | 62.5% | 77.0% | 89.1% | 93.8% | 0.729 |
| 1.2 | 59.4% | 81.2% | 85.9% | 93.8% | 0.706 |

**检索层面是实打实的提升**（R@1 +6.3pp、R@5 +4.7pp、MRR +0.035，0.5–0.8 是一段平台）。
但答案级评测反过来了：

| 配置 | citation_hit | 资料不足 | 平均上下文 | 平均检索耗时 |
| --- | --- | --- | --- | --- |
| 默认（稠密 + FTS） | **73.4%** | **23/64** | 2377 字 | 355 ms |
| 加稀疏（w=0.8） | 68.8% | 22/64 | 2338 字 | 599 ms |

逐条对比有 11 条翻转：4 条变好、7 条变差。原因是稀疏这一路按 token 权重匹配，**能把"这篇文档"
顶到前面，但顶上来的是文档里提过这个词、却不含答案的那一块**——`附魔台最高能附到多少级`、
`甘蔗怎么自动收割` 都是这种：文档对了，切到的那块是"合成配方"而不是"附魔等级"。

**结论：默认关闭**（`ask.py --use-sparse`、`service.py` 的 `MC_RAG_USE_SPARSE=1`），索引和服务都留着，
做"宁滥勿缺"的粗召回时手动开。

### 意图识别（P2：中文 BERT 微调，已接入问答）

参考模板（`Rag_qa逐字稿.txt`）里，用户问题先过一个二分类器：非专业问题（闲聊、别的游戏、别的技术栈）
直接交给大模型，不浪费一次向量化 + 两次召回。我们用自己的**中文 BERT**（`models/bert-base-chinese`）
微调了一个 2 分类器：

```powershell
$py = 'D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe'

# 1) 造数据：DeepSeek 生成专业问题/闲聊问题（需要 DEEPSEEK_API_KEY）
$py scripts\gen_intent_data.py --per-class 400
#    增量补某一类（按文本去重并进已有文件）
$py scripts\gen_intent_data.py --only neg --per-class 1500 --merge-into data\intent_train.jsonl

# 2) 训练（GPU，几秒一个 epoch）
& $py scripts\train_intent.py --train data\intent_train.jsonl --out models\intent_clf_mc --epochs 5

# 3) 起服务 + 业务口径检查
& $py scripts\serve_local_intent.py --model-dir models\intent_clf_mc --port 8102
$py scripts\eval_intent.py

# 4) 问答时打开意图门
$py scripts\ask.py "你好呀" --intent-gate --collection mc_chunks_bgem3 `
    --embed-base-url http://127.0.0.1:8100/v1 --embed-model bge-m3 --embed-key local
```

数据与指标：

- 训练集 **3369 条**（专业 1632 / 非专业 1737），由 40+30 条种子问题让 DeepSeek 扩写，按文本去重合并。
- `bert-base-chinese` + `num_labels=2`，AdamW `lr=3e-5`、batch 32、5 个 epoch，按 macro-F1 存最优：
  **验证集 99.6% / macro-F1 0.996**（混淆矩阵 tp 242 / tn 260 / fp 0 / fn 2）。
- 业务口径（64 条真实评测问题 + 24 条闲聊/别的游戏）：**专业问题 64/64 全部放行，非专业 23/24 被拦下**；
  唯一漏拦的 `红烧肉怎么做` 进了 RAG 也只会答"资料不足"，代价可以接受。
- 领域词表兜底（`llm/intent.py` 的 `MC_TERMS` + `has_mc_term`）：分类器曾把
  `Iris 和 OptiFine 有什么区别`、`Fresh Animations 需要什么前置模组` 以 0.99 的置信度判成闲聊
  （负样本里全是 Python/Docker 这类英文技术名词），所以命中领域词一律放行——
  **宁可多检索一次，也不要把真问题挡在门外**。
- 收益：闲聊那一问只花 181 tokens（不检索），而走完整 RAG 的一问约 2065 tokens。

### FQA 问答库（P3：现成数据调研 → 反向造 → 近似直答）

参考模板里的 `mysql_fqa` 层：用户问题先查问答库（Redis + jieba + BM25，softmax 阈值 0.85），
命中直接返回，未命中才转 RAG。我们先去找现成数据，再决定怎么做。

**① 现成问答对：只有英文，用不上**

| 来源 | 情况 |
|---|---|
| HuggingFace | 本机直连 / hf-mirror / raw.githubusercontent **全部超时**（Zenodo、Kaggle、Gitee 能通） |
| Zenodo 11568799 `Minecraft_QA-pairs_Instruction_Dataset` | 可用，**39 万条**，CC-BY-4.0，单文件 126 MB；抽样 200 KB 全是英文（`What are the changes in 1.13-pre5…`，CJK 字符数 0） |
| Kaggle | 有若干 minecraft 数据集，同样英文 |
| ModelScope | `dolphin/datasets` 接口 200 但 Name 过滤不生效，返回无关数据集；`/api/v1/datasets` 报 500 |

结论：39 万条英文问答对和我们的中文语料/中文提问对不上，翻译成本高且质量不可控 →
**从自己的语料反向造中文问答对**。

**② 反向造：5968 条问答对**

```powershell
# 从 chunks 里按 doc_type 分层抽样（sqrt 权重，避免 wiki 淹没长尾），让 DeepSeek 照着片段出题
$py scripts\gen_fqa.py --limit 2000 --per-chunk 3 --workers 5 --out data\fqa.jsonl
# 建向量 + 入 Milvus（集合 mc_fqa）
$py scripts\build_fqa.py
```

- 1999 个片段 → **5968 条问答对**（空 1 / 重复 6 / 失败 0），10.9 分钟、约 25 万 tokens。
- 答案被要求"只依据片段、1–4 句、带数字/机制/配方"，所以样例都是可直接回答的形态：
  `流体任务里1000mB等于多少桶？` → `1000mB=1B=1桶。`
- `scripts/build_fqa.py` 过滤掉答案短于 12 字的，最终入 Milvus **5923 条**（21.5 秒）。

**③ 阈值：0.92 才敢直答**

拿 64 条评测问题问问答库 top1（`scratch/probe_fqa_threshold.py`）：

| 相似度 | 例子 | 判断 |
|---|---|---|
| 0.991 | `潮涌核心怎么激活` → `潮涌核心怎么才能激活？` | 同义改写，可直答 |
| 0.937 | `数据包放在哪个文件夹` → `这个数据包要放在哪些文件夹里？` | 可直答 |
| 0.798 | `附魔台最高能附到多少级` → `抢夺附魔最高几级？` | **问错东西，不能直答** |
| 0.603 | `信标怎么激活` → `潮涌核心怎么才能激活？` | 完全不相关 |

阈值扫描：0.60 → 64/64 命中、0.75 → 25 条、0.80 → 10 条、**0.85 → 3 条**。
"命中"里与标准答案同文档的比例极低，说明**问答库 top1 相似 ≠ 问的是同一件事**。
所以默认阈值定在 **0.92**：只吃"近似重复问法"，其余全部交回 RAG。
（参考模板用 0.85 是因为它面向真实日志里的高频重复提问；我们这批合成问答对更适合当
"精确命中 + 缓存"，不适合当主检索。）

**④ 接进问答：150 ms 直答 vs 1.9 s 检索+生成**

```powershell
$py scripts\ask.py "潮涌核心怎么激活" --fqa --intent-gate `
    --collection mc_chunks_bgem3 --embed-base-url http://127.0.0.1:8100/v1 --embed-model bge-m3 --embed-key local
```

HTTP 侧默认开着（`MC_RAG_FQA=0` 可关），响应里多一个 `gate` 值：

| 问题 | gate | 耗时 | 答案 |
|---|---|---|---|
| `潮涌核心怎么激活` | `fqa`（相似度 0.991） | **186 ms** | 潮涌核心只在它的3×3×3范围内都充满水时才能激活。 |
| `数据包放在哪个文件夹` | `fqa`（0.937） | **150 ms** | 需要放进世界存档的 datapacks 和 resourcepacks 文件夹。 |
| `红石中继器怎么调延迟？` | `rag`（未过阈值） | 1912 ms | 4 个档位、点击切换、2/4/6/8 游戏刻… |

页面上命中时会显示一条 `问答库直答 · 命中「…」（相似度 0.991）` 的说明，不装成检索结果。

**⑤ 覆盖率怎么办**：现在只有 5923 条问答对，64 条评测问题里能直答 2 条（3%）——
这是"安全但不省事"的现状。要真正省下生成成本，得把问答对扩到 3–5 万条（约 2–3 小时 DeepSeek 调用），
或者等有真实用户日志后再从高频问题补 —— 两者都留到有流量之后再做。

## 服务化：HTTP API + 单页问答（`serve/`）

命令行只是自测手段；真正给人用的是这里。**纯标准库** `http.server`，没有 Flask/FastAPI，
换来的是"拷过去就能跑"（小主机上不用装任何 Python 包）。

```powershell
# 问答服务要调 DeepSeek，key 从环境变量读（不写进代码/配置）
$env:DEEPSEEK_API_KEY = 'sk-...'

# 一次把 8100 向量 / 8101 重排 / 8102 意图 / 8103 稀疏 / 8080 问答 全部拉起来（含健康检查）
$py scripts\start_stack.py

# 只看状态 / 停掉
$py scripts\start_stack.py --status
$py scripts\start_stack.py --stop

# 也可以只起问答服务（模型服务已在跑时）
$py scripts\serve_api.py --port 8080 --collection mc_chunks_bgem3
$py scripts\serve_api.py --lan          # 监听 0.0.0.0，手机同网段可打开

# 检索默认用 稠密 + FTS 两路；要加 bge-m3 稀疏那一路：
#   $env:MC_RAG_USE_SPARSE = '1'  （见上文评测：检索加分、答案减分，默认关）
```

打开 <http://127.0.0.1:8080> 就是一个问答页面：底部输入框（Enter 发送、Shift+Enter 换行）、
答案里的 `[n]` 可以点，点了会展开"引用与检索到的片段"并高亮对应来源；顶部五个小圆点
（向量 / 重排 / 意图 / Milvus / FTS）是实时健康状态，30 秒刷新一次。

| 路由 | 说明 |
| --- | --- |
| `GET /` | 单页问答界面（`serve/page.py`，12 KB，无构建步骤） |
| `GET /api/health` | 各依赖探活 + 当前配置 + 进程内统计；`--deep-health` 时额外查 Milvus 行数 |
| `POST /api/ask` | `{"question": "...", "top": 6, "doc_type": "wiki"}` → 答案 + 引用 + 用量 + 耗时 |

```powershell
# 直接调 API
$body = '{"question":"红石中继器怎么调延迟？"}'
Invoke-RestMethod -Uri http://127.0.0.1:8080/api/ask -Method Post -ContentType 'application/json' -Body $body
```

响应里 `gate` 说明走了哪条路：`rag`（正常检索 + 生成）或 `chitchat`（意图判定为非 Minecraft 问题，
不检索、`sources` 为空）。`citations` 是答案真正引用的来源（带 `url`），`sources` 是检索到、
送进上下文的全部片段，两者分开方便前端做"引用了但没检索到"这类检查。

实测（本机 4060 笔记本，本地 bge-m3 + DeepSeek）：

| 问题 | 通道 | 耗时 | tokens | 引用 |
| --- | --- | --- | --- | --- |
| 红石中继器怎么调延迟？ | rag | 2.29 s | 2897 | 1（红石中继器 › 用途 > 延迟信号） |
| 工业时代2 的核反应堆怎么发电 | rag | 2.93 s | 1450 | 3（IC2 相关教程） |
| 你好呀，今天有点无聊 | chitchat | 1.25 s | 190 | 0（不检索） |
| 潮涌核心怎么激活 | fqa | 0.19 s | 0 | 1（问答库直答，相似度 0.991） |

设计上刻意做的两件事：

- **服务层不复制问答逻辑**：`serve/service.py` 复用 `scripts/ask.py` 的 `build_parser()` 与
  `answer_question()`，所以改命令行参数就等于改服务参数，不会出现"两套默认值"的漂移。
- **懒初始化**：Milvus 连接与 embedding 客户端在第一次提问时才建，服务启动不依赖这些依赖是否就绪；
  健康检查失败只影响页面的小圆点，不影响进程活着。

## 存储与检索：MySQL + Redis + Milvus（已在本机 Docker 跑通）

按 edu_rag 的做法（MySQL 存元数据、Redis 做缓存、Milvus 存向量），三个组件都跑在
Docker 里：MySQL **3307**、Redis **6379**（密码 123456）、Milvus **19530**（etcd + MinIO 是它的依赖）。

```powershell
# 1) 起数据层（首次自动建库建表；镜像已按本机 tag 改，避免 Docker Hub 拉不动）
docker compose -f deploy/docker-compose.yml up -d
docker ps --format "{{.Names}} | {{.Status}}"      # 五个容器都要 healthy

# 2) 导入向量（走 Milvus REST，无 pymilvus；--recreate 会重建集合）
$py scripts/import_milvus.py --uri http://127.0.0.1:19530 --db default --collection mc_chunks --batch 500 --recreate

# 3) 导出 MySQL 种子 SQL，并在容器内导入（不需要本机 mysql 客户端）
$py scripts/export_mysql.py
docker cp data\mysql_seed.sql mc_rag_mysql:/tmp/seed.sql
docker exec mc_rag_mysql sh -c "mysql -uroot -p123456 --max-allowed-packet=64M mc_rag < /tmp/seed.sql"

# 4) 召回评测（fts / milvus / milvus-hybrid / local / hybrid）
$py scripts/eval_retrieval.py --backend milvus-hybrid --top 10 --milvus-db default
```

实测：Milvus 导入 74676 行用 135 秒（约 550 行/秒）；MySQL 入库后 `documents` 19172 行、
`chunks` 74676 行；Redis 用 `store\redis.py`（手写 RESP2，无 redis-py）ping/set/get/ttl 全部通过。

没有 Docker 也能验证整条链路：`scripts/mock_milvus.py`（内存版 Milvus REST，19530 端口）
+ `scripts/mock_embed_server.py`（假 embeddings）。实测导入 3420 行耗时 2.7 秒，
自检索 top-1 命中自身（相似度 1.0），第二三名是同条目的相邻块——说明切分、向量、检索三段的
语义连贯性是对的。

向量库里只放 `chunk_id / doc_id / doc_type / title / heading_text / url / char_count`，
正文留在 MySQL（`documents` 19172 行、`chunks` 74676 行），命中后按 `chunk_id` 回查。
Redis（`store/redis.py`，手写 RESP，无 redis-py）留给检索结果缓存和热词统计。

评测集在 [data/eval_queries.jsonl](data/eval_queries.jsonl)（**64 条**中文问题，覆盖 wiki 机制、
模组、教程、光影、资源包五类），由 `scripts/build_eval_set.py` 生成：内置 48 条"问题 + 标题提示"，
按"标题包含提示且最短"解析到 doc_id，需要精确指定时提示可直接写 `id:mcmod:class:683`。
模组类条目额外带 `expected_doc_ids`（该主页 + 同族教程），`hit_rank` 按集合判定命中。
改一行加一条即可扩充，重跑脚本会自动备份旧集到 `data/eval_queries_v1.jsonl`。

## 清洗规则

保留：正文段落、标题层级、列表 / 定义列表、表格文本、图注（`图注：…`）、版本适用说明。

丢弃（`config.ini` 的 `[clean]` 可调）：

- `drop_tags`：`script/style/img/svg/...`
- `drop_classes`：目录 `toc`、编辑链接 `mw-editsection`、导航框 `navbox`、
  引用角标 `reference` 与参考文献 `reflist/mw-references-wrap`、分类栏 `catlinks`、
  「主条目」提示 `hatnote`、画廊 `gallery` 等
- `drop_table_classes`：`navbox`、`crafting`（合成表几乎是图标，转文本无意义）
- 后处理：折叠空白、去连续重复行、删除空的栏目标题

## 已知限制

- **切分是启发式的**：按 Markdown 标题 + 长度切，跨小节的长论证会被切开；表格行按 1000 字上限截断后
  仍可能把一张表拆到两块里（块尾保留 100 字重叠缓解）。
- **运行环境**：代码只用标准库，`$py`（3.15.2）即可跑；但 `pip` 在本机沙箱里
  装包会报 `[Errno 13] Permission denied: '...pip-unpack-*.whl'`，需要全权限（或自己在终端里）安装。
  已验证 conda 的 Python 3.13.9 + `pip install --target .pyenv13 numpy` 可行，后续接
  `pymilvus` / reranker 时用它。
- **表格被压平**：`rowspan/colspan` 会丢失，合并单元格的文字可能连在一起；部分图例表会变成
  「黄色 | 加入了该方块。」这类行，属可接受的噪声。
- **图片信息丢失**：只保留图注文字，不抓图片本身（合成表因此被整体丢弃）。
- **sitemap 不是全站**：`NS_0-0.xml` 去重后 8226 条，站点声明正文条目 10573 条，
  差额主要是重定向页 / 未收录页；Tutorial 命名空间（9998）另有 452 条，合计 8677 条已全部抓取。
- **依赖页面结构**：清洗按 MediaWiki 1.45 的 `div.mw-heading` 结构写，站点大改版需要调整
  `html_cleaner.py`；MC百科的容器类名同理。
- **分类模式拿不全**：robots 禁止 `?pagefrom=` 翻页，每个分类最多第一页。
- **MC百科只取了部分**：`/class` 共 32199 条，本项目按 id 顺序取前 3000 个模组 + 早期分片补量，
  最终 4074 个模组；教程列表实际只有 5180 条唯一 ID（已全抓，1678 条正文过短被跳过）；
  整合包全量 1116 条。物品页（12593 条）未抓——单条约 1 千字，价值不如模组页。
- **MC百科限流严格**：2026-11-07 因 4 并发被封 IP，须单进程、≥1.5 秒间隔（封禁详情见上文）。
- **光影正文偏短**：Modrinth 的 body 是作者写的介绍，平均 1.5–2.6 千字，没有 Wiki 那种
  系统性的机制说明；资源包更短（几百字）。
- **物品页偏薄**：MC百科的物品页只有约 1 千字，价值不如模组页。

## 合规提示

抓取前请确认你遵守各站点的授权协议与使用条款；商用或再分发前请自行核实。
默认的 `user_agent` 请换成带你自己联系方式的字符串。

- **Minecraft Wiki**：[授权协议](https://zh.minecraft.wiki/w/Minecraft_Wiki:版权)。该站 robots.txt 对
  **AI 训练/搜索类爬虫整站禁止**（`GPTBot`、`CCBot`、`ClaudeBot`、`Google-Extended`、
  `PerplexityBot`、`Bytespider` 等一律 `Disallow: /`）。本项目用的是自定义 UA `MC-RAG/0.1`，
  命中 `*` 组，技术上 `/w/` 页面与 sitemap 是允许的；但用于训练、公开发布或商业用途前，
  建议先站内确认授权，并保持低速率（默认 1 秒/请求，全量 8677 条约 3.5 小时）。
- **MC百科**：robots.txt 只禁编辑入口，但站点有防火墙限流；**必须单进程、≥1.5 秒间隔**，
  并发会直接封 IP。封禁期间的响应是 HTTP 200 + 373 字节的提示页，务必检查正文长度。
- **Modrinth**：公开 API，限额 300 请求/分钟；项目介绍由作者发布，遵守 CC BY-NC-SA 等各自协议。

## 第三阶段：Agent 化（`agent/`）

在一期检索服务之上加了一层"会规划、有状态、能调工具"的壳，不改检索层：

```
agent/
  config.py      # 全部常量走 MC_AGENT_<KEY> 环境变量
  runtime.py     # 极小状态图（add_node / add_edge / add_conditional / run + trace）
  memory.py      # sqlite 会话记忆（turns + sessions），可摘要压缩
  llm.py         # ChatClient 封装 + 流式（SSE）+ JSON 输出
  tools.py       # 工具注册表：search_kb / fetch_wiki_page / list_game_versions / check_mod_compat
  pending.py     # 低置信问题待办池（data/agent_pending.jsonl）
  agents/qa.py   # QA Agent 图：FQA 直答 → 意图门 → 检索 → 置信度分档 → 拼提示词
  server.py      # HTTP + SSE（默认 8090），与一期 8080 并存
  page.py        # 单页界面（流式、引用可点、健康小圆点）
  cli.py         # ask / chat / tools / tool / health / pending
```

### QA Agent 的走法

```
guard_fqa ──命中(≥0.92)──► 问答库直答（不调 LLM，约 150 ms）
    │未命中
route_intent ──闲聊──► 闲聊回复（不检索）
    │专业
retrieve ──► assess ──低置信──► 承认资料不足 + 进待办池
                 │高/中
            build_prompt ──► SSE 流式生成 + [n] 引用
```

置信度用**命中块的稠密余弦**判档（`CONF_HIGH=0.62` / `CONF_MID=0.52`），
不是 RRF 分——RRF 只反映名次，没法回答"这条资料到底像不像"。

### 起服务

```powershell
# 依赖：Milvus/MySQL/Redis 容器 + 本地 bge-m3(8100) + 意图服务(8102)
$env:DEEPSEEK_API_KEY="sk-..."
$py -X utf8 -m agent.server          # http://127.0.0.1:8090
$py -X utf8 -m agent.cli ask "红石中继器怎么调延迟？"
$py -X utf8 -m agent.cli tool check_mod_compat --args '{"project":"sodium","game_version":"1.21.1","loader":"fabric"}'
```

### 实测（本机）

| 场景 | 通道 | 耗时 | 说明 |
| --- | --- | --- | --- |
| `潮涌核心怎么激活` | 问答库直答 | 146 ms | 相似度 0.991，0 token |
| `你好呀，今天有点无聊` | 闲聊 | 1.26 s | 不检索、不引用 |
| `附魔台最高能附到多少级？` | 知识库 + 流式 | 2.46 s / 330 帧 | 命中 `mcwiki:附魔台`，答案带 [1][2][4] |
| `红烧肉怎么做` | 知识库（中置信） | 1.6 s | 模型主动说"资料不足"并解释哪块资料对不上 |

### 设计取舍

- **不引 langgraph**：主工程 Python 3.12 装不了第三方包；`agent/runtime.py` 只保留
  节点/普通边/条件边/trace 四个语义，将来要换 langgraph 可以逐行对应迁过去。
- **图只管路由**：生成放在图外，HTTP 层才能边生成边推 SSE。
- **FQA 与意图都是"快速通道"**：任一服务不可用就静默回退到 RAG，不让整条链路挂。
- **低置信不硬答**：落 `data/agent_pending.jsonl`，是后续补语料/调阈值的依据。

### 排障 Agent（`agent/agents/setup.py` + `agent/crashlog.py`）

贴一份 crash-report，输出"主因 + 怀疑对象 + 具体修复步骤"。流程是**先取证再判断**：

```
parse（正则解析版本/加载器/模组/异常/签名）
  → check_mods（对日志里的模组逐个查 Modrinth 声明的版本与加载器）
  → search_kb（拿崩溃特征去查知识库，找已知问题）
  → diagnose（LLM 只做归纳，输入是已确认的证据 + 兼容性核对结果）
  → compose（渲染成带风险标注的步骤清单）
```

- 解析器认 Forge / NeoForge / Fabric 三种日志方言；加载器优先看调用栈包名
  （`net.neoforged` / `net.minecraftforge` / `net.fabricmc`），避免被 `fabric-api` 这种模组名带偏。
- 兼容性核对是**三态**：`supported` / `not_supported` / `unknown`。查不到（不在 Modrinth 上）
  不算不兼容证据，只有明确 `not_supported` 才会进"怀疑对象"。
- 修复动作带风险标注（低/中/高），高风险项提示先备份；不生成任何自动下载。

```powershell
$py -X utf8 -m agent.cli diagnose --file data\samples\crash_neoforge.txt --show-trace
```

实测（样例日志：NeoForge 1.21.1、9 个模组、`NoSuchMethodError`）：

| 阶段 | 结果 |
| --- | --- |
| 解析 | neoforge / 1.21.1 / Java 21.0.4 / 9 个模组 / 签名 `api_mismatch, loading` |
| 兼容性核对 | 12 次 Modrinth 查询，`sodium-extra`、`sodium`、`iris` 均 not_supported |
| 诊断 | 主因 = sodium-extra 调了 1.21.1 不存在的 `BlockModel.fromJson`，置信度 0.85–0.90 |
| 全程 | 14.8 s |

### 编排器（`agent/orchestrator.py`，P3）

一句话进来先判断交给谁：

```
looks_like_crash（日志特征 ≥2 条）→ pipeline：setup 排障 → 按主因追问 qa 补知识
"崩溃/闪退/启动不了"但没贴日志 → pipeline：给自查清单 + 要日志（不硬猜）
其余 → LLM 路由到 qa / setup / pipeline（失败回落 qa）
```

- **能确定性判断就不问模型**：粘贴了 crash-report 就没必要花 token 让它选。
- `pipeline` 的第二步问题由排障结论生成（"<嫌疑人模组> 是做什么的、怎么正确安装"），
  这样第二段回答能落在"这个模组该装哪个版本"上，而不是重复一遍诊断。
- 「智能助手」入口默认不选中：日常问题走问答更快，多一次路由 LLM 调用是有成本的。

实测（`POST /api/orchestrate`，面板见 `logs/assistant_create.png`）：

| 输入 | 路由 | 结果 | 耗时 |
| --- | --- | --- | --- |
| 做个数据包，每 5 秒给最近的玩家一个苹果 | `create`（规则 0.88） | 生成 6 文件 zip 并给下载链接 | 2.8 s |
| 我的游戏一启动就崩溃了，怎么排查 | `pipeline`（规则 0.72） | 要日志 + 三步自查清单 | 1.5 s |
| 红石中继器怎么调延迟？ | `qa`（LLM 0.98） | 知识库作答 + 引用 | 3.0 s |

创作路由的规则刻意保守（有"做个/帮我写"这类动词才认；带"怎么/是什么/为什么"的疑问句一律让给问答），
7 条样本全过——判错进创作会真的生成文件，判错进问答只是白问一句。

实测：

| 输入 | 路由 | 通道 | 耗时 |
| --- | --- | --- | --- |
| 红石中继器怎么调延迟？ | qa（llm 0.98） | 知识库 | 3.0 s |
| 潮涌核心怎么激活 | qa（llm 0.98） | 问答库 | 1.1 s |
| 我的游戏一启动就崩溃了，怎么排查 | pipeline（rule 0.72） | 要日志 + 自查清单 | 1.4 s |
| 粘贴 crash-report 全文 | pipeline（rule 0.95） | setup → qa | 31 s（含 12 次 Modrinth 核对） |

### 界面

- 浅色主题（白卡片 + 薄荷绿/蓝渐变），正文改为轻量 markdown 渲染：表格、列表、标题、行内代码、
  `[n]` 引用可点。
- 新增「自动路由」开关；`?q=问题` 可直接带问题打开页面（方便截图/分享）。
- `?create=一句话需求` 直接跑创作 Agent（同样方便演示），`#create` / `#crash` 展开对应面板。

### 创作 Agent（`agent/agents/create.py` + `agent/artifacts.py`，P2）

输入一句话，产出**能直接用的东西**：数据包 zip（下载丢进 `world/datapacks/` 即生效）、命令清单、
红石时序方案。

```powershell
python -m agent.cli create --text "做个数据包，每 5 秒给最近的玩家一个苹果" --show-trace
python -m agent.cli create --text "做一个 13 游戏刻延迟的红石电路"
```

| 环节 | 做法 | 为什么 |
| --- | --- | --- |
| 意图 | `_guess_kind`：含"数据包/datapack/mcfunction"→ datapack；"红石"+刻/秒 → redstone；`/` 开头或"命令" → command | 关键词能定的事不问模型 |
| 检索 | `tools.search_kb` 取 4 条语法/机制片段塞进提示词 | 让模型写 `execute`/`schedule` 时少编语法 |
| 生成 | `llm.chat_json`，只收 JSON（functions/commands/install_steps/notes） | 结构化才好校验、好打包 |
| 校验 | `artifacts.validate_command`：命令名白名单（约 50 个）+ 括号/引号配平；**mcfunction 里不带 `/` 也放行** | 拦"模型编了个不存在的命令"，不拦合法写法 |
| 自修 | 校验不过把问题清单回灌，最多改 2 轮，仍不过就带着问题交付 | 比静默失败好，用户能看到哪条可疑 |
| 打包 | 写 `pack.mcmeta` + `data/<ns>/function/*.mcfunction` + `tick`/`load` 的 tag 文件，zip 存 `data/artifacts/` | 产物必须是"下载就能用" |
| 红石 | `plan_delay(ticks)` 纯算术拆档位（每档 2–8 刻），余数提示用火把/比较器 | 延迟是算术题，模型算 13 刻会编 |

实测（本机，DeepSeek）：

| 输入 | 产物 | 耗时 |
| --- | --- | --- |
| 每 5 秒给最近玩家一个苹果，进服欢迎一句 | `apple-every-5s-*.zip`，6 个文件（tick/load/give_apple + 两个 tag） | 2.8 s |
| 做一个 13 游戏刻延迟的红石电路 | 无文件；给出 8+4 刻两个中继器 + 1 刻余数方案 | 3.0 s |

数据包内容示例（`tick.mcfunction`，每刻自增、满 100 刻发苹果并归零）：

```mcfunction
execute if score #timer apple_timer matches 100.. run function apple_timer:give_apple
execute if score #timer apple_timer matches 100.. run scoreboard players set #timer apple_timer 0
scoreboard players add #timer apple_timer 1
```

下载走 `GET /api/artifact/<文件名>`（只认 `data/artifacts/` 下的 `.zip`，`basename` 去掉路径穿越）。

### 工具自主调用（`agent/agents/loop.py`）

固定流程（QA 图）解决"查一下再答"，但有些问题要**交叉核对**：既要查这模组在 1.21.1 能不能用
（Modrinth 的 game_versions），又要知道它到底优化了什么（知识库）。这时候让模型自己决定调什么：

```powershell
python -m agent.cli loop --text "Sodium 在 1.21.1 的 Fabric 上能用吗？它主要优化了什么？" --show-sources
```

| 环节 | 做法 |
| --- | --- |
| 调度 | `llm.chat_tools()` 走 OpenAI 兼容的 `tools` / `tool_call`，原生 function calling，不自己解析"Action:"文本 |
| 工具 | 复用 `agent/tools.py` 的四个：`search_kb` / `fetch_wiki_page` / `list_game_versions` / `check_mod_compat` |
| 回灌 | 工具结果 JSON 截断到 4000 字符再作为 `role=tool` 消息写回，避免一次抓 wiki 撑爆上下文 |
| 收手 | 最多 4 轮；跑满就追加一句"工具调用到上限，请只根据已有结果作答"，逼它收口而不是继续调 |
| 观测 | 每步记录 `round/tool/args/ok/ms/summary`，页面把"第几轮调了什么、拿到几条"全列出来 |

实测（Sodium 那条，3.99 s）：第 1 轮并发调 `check_mod_compat{project:sodium, game_version:1.21.1, loader:fabric}`
（696 ms，返回 `compatible=True` 但版本列表里只有 26.2/26.3）+ `search_kb{Sodium 优化 渲染 性能, doc_type:mod}`
（285 ms，6 条片段），第 2 轮直接作答，并在答案里**主动指出工具结果自相矛盾**（标了 compatible 但版本列表
没有 1.21.1），建议去 Modrinth 按版本筛——这正是不该让模型"凭记忆补全"的地方。

### 多 Agent 工作台（P4：`agent/page.py` 五个入口）

导航顺序按"使用成本"排：**便宜、明确的支线在前，能力最全的主入口放最后**——
默认进来是问答，用户不必先想"我该点哪个"；只有确实想"一句话办事"时才走最后一个。

| 位置 | 入口 | 后端 | 用在哪 |
| --- | --- | --- | --- |
| 1 | 问答 | `POST /api/stream`（SSE） | 日常提问，最快的路（问答库直答 ≈150 ms） |
| 2 | 排障 | `POST /api/diagnose` | 上传或粘贴 crash-report（先过"是不是 MC 日志"闸门） |
| 3 | 创作 | `POST /api/create` | 一句话生成数据包并下载 |
| 4 | 论坛 | `/api/posts*` | 发帖、审核、互动 |
| 5 | **智能助手**（"对话办事"） | `POST /api/orchestrate` | 一句话说清要什么，由编排器决定查库 / 排障 / 做数据包 |

关于"智能助手"（原"自动路由"）：

- 它是**唯一一条会真的动手做事**的路径：命中创作特征就直接生成 zip 并给下载链接，命中崩溃特征就走
  排障流水线，其余交给知识问答。规则先判（崩溃 ≥2 条特征 0.95、创作动词 0.88、故障词 0.72），
  规则不认识才问模型，模型挂了回落问答——**任何一步失败都不会把请求丢掉**。
- 它也是最贵的一条（多一次 LLM 调用、可能多一轮检索），所以放最后、默认不选中、视觉上只做轻强调。
  日常问题走上面的支线更快也更省。

**工具循环（`POST /api/loop`）不再单独列入口。** 它实现的是"模型自己决定调哪个工具、调几次"，
业务价值和智能助手重叠：同样是查知识库 + 核 Modrinth 兼容性，但它是另起一条对话流程，用户还得自己
判断"这问题值不值得开工具循环"。现在这套能力留在两处：`agent/agents/loop.py`（库）与
`python -m agent.cli loop --text "..."`（命令行调试）；页面上的工具调用过程，改由排障/创作结果里的
`.steps` 面板展示，够用且不增加认知负担。

前端实现只有三件事：模式切换、结果渲染、健康状态。没有 npm 依赖、没有打包步骤，`page.py` 里就是
一个 HTML 字符串（约 600 行，含内联 CSS/JS），改完重启 `python -m agent.server` 即生效。

几个细节：

- 答案里的 `[n]` 渲染成可点角标，点一下高亮下方对应来源（`.src .item[data-n]`）。
- 轻量 markdown 渲染：表格（`|a|b|` + 分隔行）、`###` 标题、有序/无序列表、行内代码、`**粗体**`。
  表格是必须的——模型答"中继器档位与延迟"这类问题几乎一定会用表格；有序列表跨空行续编号（否则每条都从 1 开始）。
- `.steps` 面板：第几轮、哪个 agent / 工具、参数、成功与否、耗时。
- 顶栏五个健康点每 30 s 轮询 `/api/health`，挂了变灰。
- 深链接：`?q=问题`（问答/助手）、`?create=一句话`（创作）、`?comments=<id>`（展开该帖评论）、
  `#auto` / `#crash` / `#create` / `#forum` 直接进对应模式（`#tools` 旧链接落到智能助手）——截图和分享都用得上。
## 登录与权限（`store/auth.py`）

目标是给论坛打底：账号、密码哈希、会话、角色（普通用户 / 审核员）。不做花活，先保证三件事做对。

### 密码怎么存

- 算法 **scrypt**（`hashlib.scrypt`，标准库自带），每用户独立 16 字节盐，
  参数 `n=16384 / r=8 / p=1 / dklen=32`，单次约 60–120 ms。
- 存成自描述字符串，换参数或换算法时老密码仍能验证：

  ```
  scrypt$16384$8$1$<salt_b64>$<hash_b64>
  ```

- 校验用 `hmac.compare_digest`（常数时间），登录失败时**即使账号不存在也跑一次哈希**，
  避免"这个用户名存不存在"被时序探测出来。
- 连续错 5 次锁 15 分钟（`failed_count` / `locked_until` 落库，重启不清零）。

### 会话怎么存

- 令牌 `secrets.token_urlsafe(32)`，**数据库里只存它的 sha256**——库泄露也拿不到可用 token。
- 有效期 7 天，剩余不足 1 天时自动续期（论坛用户不会天天来）。
- 浏览器侧用 `HttpOnly; SameSite=Lax; Path=/` 的 Cookie，同时接口也接受 `Authorization: Bearer`。

### 角色

| 角色 | 值 | 能做什么 |
| --- | --- | --- |
| 普通用户 | `user` | 提问、发帖（待做）、管理自己的内容 |
| 审核员 | `moderator` | 上面全部 + 用户管理（改角色 / 停用）、后续审核帖子 |

**自助注册只能是 `user`**；审核员必须由服务器上的命令行提升，避免"第一个注册的人把自己变成管理员"。

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/auth/register` | 注册并直接登录（返回 token + 用户） |
| POST | `/api/auth/login` | 登录 |
| POST | `/api/auth/logout` | 登出（清 Cookie + 删会话） |
| GET | `/api/auth/me` | 当前用户（未登录返回 `{"user": null}`） |
| POST | `/api/auth/password` | 改密码（要旧密码；改完所有登录态失效） |
| GET | `/api/admin/users` | 用户列表（**仅审核员**） |
| POST | `/api/admin/users/<id>/role` | 改角色（仅审核员） |
| POST | `/api/admin/users/<id>/disabled` | 停用/启用（仅审核员） |

### 运维命令

```powershell
python scripts/manage_users.py list
python scripts/manage_users.py create --username admin --password '你的密码' --role moderator
python scripts/manage_users.py role --username someone --role moderator
python scripts/manage_users.py disable --username someone      # 加 --enable 恢复
python scripts/manage_users.py passwd --username someone --password '新密码'
```

### 界面

顶栏右侧「登录 / 注册」弹出对话框（登录 / 注册两个 tab，回车提交），登录后显示昵称 + 角色徽章；
审核员多看一个「用户管理」按钮，里面可以直接改角色、停用账号。`?login=1` / `?register=1` 可直接打开对话框。

### 账号存哪：默认 MySQL，SQLite 兜底

- 现在默认走 **MySQL**（`mc_rag.users` / `mc_rag.sessions`），`MC_RAG_AUTH_BACKEND=auto` 时探测到 MySQL 就用它，
  连不上自动退回 `data/auth.db`（SQLite）。
- 依赖是 `pymysql`（已装进 conda 3.12 环境）；`store/db.py` 把 pymysql 包成 sqlite3 风格，
  `AuthStore` / `ForumStore` 里还是 `conn.execute("... ?", params)` 的写法，换库不用改业务代码。
- 老库的账号用 `scripts/migrate_auth_to_mysql.py` 搬过来（按用户名幂等，密码哈希原样保留）：
  已迁 `admin`（审核员）、`tester`（普通用户）。SQLite 那份还在，作为离线兜底。

### 还没做的

- 邮箱/手机验证（现在是用户名 + 密码，没有找回渠道，忘了只能管理员重置）。
- CSRF token：目前写操作靠 `SameSite=Lax` 挡跨站表单提交，后面加双提交 token。
- 封禁原因、操作审计列表页（审计数据已经在 `forum_reviews` 里）、发帖频率限制。

## 论坛与多模态（`store/forum.py` + `agent/media.py` + `agent/agents/moderate.py`）

发帖走"机器审核 → 管理员确认"两道关，数据落 MySQL，附件（图片/文档）落磁盘、库里只存元数据。

### 数据模型（`mc_rag` 库）

| 表 | 作用 | 关键字段 |
| --- | --- | --- |
| `forum_posts` | 帖子 | `status ENUM('draft','reviewing','pending_admin','published','rejected')`、`review_json`（审核结论）、`reject_reason` |
| `forum_media` | 附件 | `kind('image'/'document')`、`sha256`、`path`、`width/height`、`extract_text`（文档抽取的正文） |
| `forum_reviews` | 审计 | 每次机器/人工结论一行，`reviewer='agent'/'admin'` |

状态流：`reviewing`（刚提交）→ 机器审核 → `pending_admin`（通过）或 `rejected`（退回，带理由）→ 管理员 `published`。

### 附件

- 图片：png/jpg/jpeg/webp/gif，≤8MB；文档：pdf/docx/md/txt/log/json，≤12MB。
- 文档会抽正文进 `extract_text`：txt/md/json 直接解码（utf-8-sig → utf-8 → gb18030），docx 读 `word/document.xml` 的 `<w:t>`，pdf 用 pypdf 取前 40 页。审核 agent 拿这段文本当证据。
- 同一份文件按 sha256 复用磁盘副本；库里的 `path` 是相对项目根的路径，读的时候做前缀校验防穿越。

### 审核子 Agent（三轨 + 视觉）

```
rules（正则）→ describe_media（视觉）→ topic（是否 MC 相关）→ safety（违规/风险）→ decide
```

- 规则轨 8 条：联系方式（微信/QQ/手机号）、短链、外挂/透视、破解/盗版、代练/卖号/私服广告、赌博。命中 high 直接退，并把证据并进安全轨（防模型漏判）。
- 主题轨要求模型判"是否与 Minecraft 相关"，`score` 语义是**相关程度**（0–1），不是置信度——踩过坑：模型会返回 `on_topic=false` 但 `score=0.99`。
- 安全轨要模型列违规项 + `severity` + 原文引用，`risk≥0.75` 或有 2 条中危 → 退。
- 判定顺序：高危违规 → 跑题（`score<0.4`）→ 风险 → 通过（落 `pending_admin`）。**Agent 从不自己发布**，最终一定要管理员点确认。

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/media` | 请求体是文件字节，文件名放 `X-Filename` 头 |
| POST | `/api/posts` | `{title, body, category, media_ids}`，同步跑审核后返回 `{post, review}` |
| GET | `/api/posts?status=&mine=1` | 列表，未发布帖只有作者/审核员可见 |
| GET | `/api/posts/<id>` | 详情（带附件与审计） |
| POST | `/api/posts/<id>/moderate` | `{action:'publish'\|'reject', reason}`，仅审核员 |
| GET | `/api/media/<id>` | 下载/内联展示（未发布帖的附件要作者或审核员） |
| GET | `/api/forum/meta` | 分类与状态的中文标签 |

### 前端

`#forum` 视图：发帖卡片（标题 / 分类 / 附件预览 / 正文）、三个 tab（全部 / 待确认 / 我的），帖子卡片按状态上色，图片内联、文档给下载链接，审核员在卡片底部直接"确认发布 / 退回"。

### 实测（`scripts/test_forum.py` 可重跑）

| 场景 | 结果 |
| --- | --- |
| 正常技术帖（图片 + md） | `pending_admin`、相关度 1.0、风险 0.05、1.5–7.5 s |
| 跑题（考研网课） | `rejected`，理由"判定与 Minecraft 无关（考研数学与英语学习…）" |
| 广告（卖号 + 加微信） | `rejected`，理由"命中高危违规：ad、contact" |
| 普通用户点发布 | 403 权限不够 |
| 管理员确认 | 200 → `published`，匿名列表可见 |
| 匿名看未发布帖 | 403 |
| 匿名下载附件 | 200（90248 字节） |

### 已知限制

- **图片理解目前不可用**：`qwen-vl-max`/`qwen-vl-plus` 返回 `404 Model not exist`，`qwen-vl-max-latest`/`qwen2.5-vl-7b-instruct` 返回 `403 access_denied`（账号没开视觉模型权限）。图片照常上传、存储、展示，但审核只能看到"含 N 张图片"，不会描述内容；`/api/health` 里 `vision:false` 就是这件事。
- PDF 只抽前 40 页；扫描版 PDF（图片型）抽不出文字，需要 OCR，目前没接。
- 没有 CSRF token，写操作靠 `SameSite=Lax`；也没有发帖频率限制和封禁原因字段。

## 社区互动：头像 / 评论 / 点赞 / 收藏

头像先只给**纯色块**，不做上传：色板放在 `store/auth.py` 的 `AVATAR_COLORS`（16 色，故意不含纯白——页面背景就是白的），用户名没选颜色时按 `sha1(username)` 稳定散列一个，所以同一个人每次进来颜色一样。

| 接口 | 方法 | 说明 |
| --- | --- | --- |
| `/api/avatars` | GET | 色板（key / 中文名 / 背景色 / 前景色） |
| `/api/auth/avatar` | POST | `{"avatar": "teal"}`，非法颜色 400 `bad_avatar` |
| `/api/posts/<id>/like` | POST | 切换点赞，返回 `{liked, count}` |
| `/api/posts/<id>/favorite` | POST | 切换收藏，返回 `{favorited, count}` |
| `/api/posts/<id>/comments` | GET / POST | 列表 / `{"body": "…"}`（≤600 字） |
| `/api/me/favorites` | GET | 我收藏的已发布帖 |

- 计数与"我点过没有"由 `_counts()` + `_viewer_flags()` 批量查（列表页一次 SQL 解决，不做 N+1），列表接口也补了作者信息，卡片才能显示头像。
- 评论**不跑审核 agent**：它挂在已发布帖下，能发帖就能评论，再加一道 LLM 会拖慢回复也翻倍成本；只校验非空与长度，违规靠管理员删帖 / 停用账号兜底。
- 图片理解当前不可用（账号没有视觉模型权限），所以含图帖在机器审核里会打 `needs_image_review`，管理员列表里显示「含图待人工看图」徽章，退回理由里也会写"N 张图片需管理员人工查看内容"。
- 前端：顶栏头像点了打开色板；帖卡底部是点赞 / 收藏 / 评论条；`?comments=<post_id>` 直接把那条评论区展开（分享用）。

## 主界面浮窗：今日农历 / 站点公告

右上角一块浮窗，默认显示今天农历 + 干支 + 值神 + 宜忌；也能一键换成公告 / 广告文字，或者关掉。

```bash
# 当前配置（公开接口，前端每次加载都取一次）
curl http://127.0.0.1:8090/api/notice
```

配置存在 `data/notice.json`，三种模式：

| mode | 显示 | 字段 |
| --- | --- | --- |
| `almanac` | 农历日期、干支、生肖、值神、宜/忌 | — |
| `text` | 公告正文 | `title` / `text` / `link` / `link_text` |
| `off` | 不显示 | — |

审核员在「用户管理」弹窗里有「主界面浮窗」表单，选模式、填文字、点保存即可（`POST /api/admin/notice`，非审核员 403）；也可以直接改 `data/notice.json` 后刷新页面。

- 农历用 `lunardate`（纯 Python，1900–2099）；干支纪日用儒略日推 `(JDN + 49) % 60`，用 1949-10-01 甲子日校准过，另外核对了 2024/2025/2026 三个春节都是正月初一。
- **宜忌是简化版**：按传统"建除十二神"（日支与月建相减）查一张人工整理的宜忌表，页面和接口里都标了"娱乐参考"。真要做通书级别的黄历得接专业排盘库，这里没装。
- 浮窗可收起成小药丸（`—`）、当天不再显示（`×`，localStorage 记日期）、窄屏（<1180px）默认收起、手机（<900px）直接不占位。

### 排障入口：先认出"这到底是不是 MC 的日志"

排障 Agent 一次要跑十几次模型调用、几十秒时间；如果有谁把自己业务系统的报错贴进来，既白烧钱也会污染结论。所以 `POST /api/diagnose` 前面加了一道**确定性闸门** `agent/logcheck.py`——纯正则打分，不打模型，几十微秒出结果。

| 证据类型 | 例子 | 权重 |
| --- | --- | --- |
| 强证据 | `---- Minecraft Crash Report ----`、`net.minecraft.*` 栈帧、`net.fabricmc.*` / `net.neoforged.*`、`Suspected Mods:`、`--fml.mods`、`Minecraft Version:`、`org.spongepowered.asm.mixin` | 3–6 |
| 弱证据 | 裸词 forge/fabric、`BlockEntity`、`[Server thread/ERROR]`、OptiFine/Sodium/Create 等模组名 | 1–2 |
| 反向证据 | Python `Traceback`、`node_modules` 栈、Go `goroutine`、Rust `panic`、`.NET`、`org.springframework`、Tomcat/Kafka 栈 | 1–4（扣分） |

判定：`score >= 4` **且**至少命中一条强证据才算 MC 日志；否则返回 **422 `not_minecraft_log`**，把命中的证据原样带回，前端直接显示"检测到 Python 异常栈"这种结论，不进入诊断流程。

```bash
# 只看判定，不跑模型
curl -s -X POST http://127.0.0.1:8090/api/logcheck -H 'Content-Type: application/json' \
  -d '{"text": "Traceback (most recent call last): ..."}'
```

排障面板支持**直接粘贴**和**上传 `.txt` / `latest.log`**（≤400 KB，浏览器端读文本，拖拽也可以），输入时 600 ms 防抖打一次 `/api/logcheck`，右上角立刻出现 `✓ 已识别为 Minecraft 崩溃报告（置信度 0.99）` 或 `✗ 看起来不是 Minecraft 的日志`。点「载入示例」可以塞一份 1.21.1 + Fabric 的样例日志试流程。

识别效果（`scripts/test_logcheck.py`，7 条样本）：

| 样本 | 判定 | 分数 | 类型 |
| --- | --- | --- | --- |
| MC 崩溃报告 | ✓ MC | 24 | crash_report |
| MC latest.log | ✓ MC | 8 | game_log |
| Python traceback | ✗ | 0 | unknown |
| Spring 业务报错 | ✗ | 0 | unknown |
| Node.js 报错 | ✗ | 0 | unknown |
| Go panic | ✗ | 0 | unknown |
| 只提"MC 崩溃了"没有日志 | ✗ | 1 | unknown |


## 限流：别让一条循环脚本把模型额度烧光

会调大模型的接口都过一道三层滑动窗口（`agent/ratelimit.py`，纯标准库，单进程内存计数）：

| 作用域 | 默认 | 环境变量 | 防的是 |
| --- | --- | --- | --- |
| global | 180 次/分钟 | `MC_RAG_RL_GLOBAL` | 整体被打爆、下游模型服务被拖垮 |
| user | 40 次/分钟 | `MC_RAG_RL_USER` | 单个登录账号刷接口 |
| ip | 12 次/分钟 | `MC_RAG_RL_IP` | 匿名刷接口、同一出口 IP 的并发脚本 |

窗口长度 `MC_RAG_RL_WINDOW`（秒，默认 60），任一作用域设成 `0` 即关闭该层。被拦下时返回 `429` + `Retry-After`：

```json
{"error": "rate_limited", "message": "请求太频繁（ip 限制 12 次/60 秒），请 43 秒后再试",
 "scope": "ip", "retry_after": 43.0, "limit": 12, "used": 12, "window": 60.0}
```

- 覆盖的接口：`/api/ask`、`/api/stream`、`/api/orchestrate`、`/api/create`、`/api/diagnose`、`/api/loop`、`/api/posts`（发帖要跑审核 agent）。**`/api/logcheck` 不过闸**——它不调模型，拦下来只会让人没法先确认日志类型。
- 身份判定：登录用户按 user id 计数，未登录按 TCP 对端 IP。`X-Forwarded-For` **默认不信**（随便加个头就能伪装），要放在反向代理后面才设 `MC_RAG_TRUST_PROXY=1`。
- 前端把 429 的话原样显示（"请求太频繁（ip 限制 12 次/60 秒），请 43 秒后再试"），不显示成"请求失败"。
- 查当前用量：`GET /api/ratelimit`（只算调用者自己那一份）。

实测（另起一个 `MC_RAG_RL_IP=2` 的实例打三次 `/api/ask`）：前两次 200，第三次 `429 retry-after: 60`，同一时刻 `/api/logcheck` 仍 200，`/api/ratelimit` 显示 `ip used=2 / limit=2`。

已知不足：计数在进程内，多实例部署要换成 Redis（`store/redis.py` 已经在跑，接上去即可）；也没有做"按 token 花销"的加权限流。

## 创作 Agent 的能力边界：能做什么、不能做什么

`agent/agents/create.py` 现在只产出**两类东西**：`mcfunction` 数据包（zip）与红石时序建议。能力边界是实测出来的，不是猜的：

| 需求 | 结果 | 耗时 |
| --- | --- | --- |
| 每 5 秒给最近的玩家一个苹果 | ✅ 6 文件 zip（`pack.mcmeta` + 3 个函数 + 2 个 tag），pack_format 48 | 2.0 s |
| 进服欢迎 + 给石剑、每 30 秒生成鸡、`/trigger` 重置 | ✅ 8 文件 zip，多函数互调、计分板声明齐全 | 4.1 s |
| 做个 1.21.4 的数据包 | ✅ pack_format **61**（按需求里的版本号算，并标注"按你给的 1.21.4 推算"） | 2.4 s |
| 让僵尸掉落钻石 | ⛔ 拒收：「改生物掉落属于战利品表（JSON）」，只给替代方案，不产出假包 | 2.5 s |
| 做个资源包换贴图 | ⛔ 拒收：「资源包不是数据包」 | 2.8 s |
| 击杀 10 只僵尸的进度 / 自定义配方 / 谓词 | ⛔ 拒收（JSON 数据文件，当前不产出） | — |

**能做的（中等复杂度）**：计时器与脉冲、周期性执行、玩家进服/死亡事件、局部区域操作、计分板与 `trigger`、函数之间互相调用、`execute` 条件链。这类需求本质是"命令 + 状态机"，模型写一版、校验器兜底，成功率不错。

**做不了的（复杂数据包）**：战利品表、进度/成就、配方、谓词、结构/维度/生物群系——它们是 `data/<ns>/*.json` 数据文件，不是 mcfunction；资源包（贴图/模型/字体）、客户端模组、插件也都不在范围内。碰到这些词会**明确拒收并说明原因**，而不是硬编一个装上去不生效的包。

这一轮加的三道静态校验（都在 `agent/artifacts.py`）：

1. **pack_format 按版本算**：表里 1.21.5→71、1.21.4→61、1.21.2/3→57、1.21/1.21.1→48、1.20.5/6→41；从需求里正则抠版本号，抠不到按 1.21.1 兜底并提示核对。
2. **函数引用必须存在**：`function ns:foo` 里的 `foo` 必须在本次生成的函数集合里，否则报"调用了不存在的函数"——这类包能装进存档、语法也对，但一触发就静默失败。
3. **计分板先声明后使用**：`score ... matches` / `trigger` 用到的目标必须有 `scoreboard objectives add`；用 `trigger` 时目标类型还必须是 `trigger`（写成 `dummy` 就永远不会被触发）。

校验不过会让模型带着错误清单改两轮（`attempts < 2`），改不好就把问题清单一起交付——人看得见总比静默失败强。

## 会话与记忆：多对话、UUID、记忆窗口、并发

### 一条对话 = 一个 UUID

- 前端用 `crypto.randomUUID()` 生成会话 id，存 localStorage（键 `mcrag_session`），刷新页面还是同一条对话；服务端只把它当字符串，不做格式假设，so 老格式 `web-xxxx` 也能用。
- **归属**：登录用户按 `u{id}` 记；未登录发一个 `mcrag_anon` Cookie（HttpOnly + SameSite=Lax，一年），cookie 里是 32 位 hex，映射成 `a{token}`。同一浏览器因此有自己的一串对话，看不到别人的。
- 越权访问别人的会话 id → `403 {"error":"这个会话不属于当前用户","code":"session_forbidden"}`；匿名用户拿 A 的 id 也照样 403（`scripts/test_sessions.py` 覆盖：12 项全过）。
- 本机单用户部署可以 `MC_RAG_ANON_SHARED=1`，所有匿名访客算同一个人（换浏览器/清 Cookie 也能看到自己的历史）；对外多人时别开。

### 会话接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/sessions` | 我的会话列表（`title / turns / created_at / updated_at`）+ 一个新 UUID 备用 |
| POST | `/api/sessions` | 新建会话，返回 `{session_id, title}` |
| POST | `/api/sessions/<id>/rename` | 改名（≤60 字） |
| POST | `/api/sessions/<id>/delete` | 删除（连带 turns） |
| GET | `/api/sessions/<id>/history` | 回放最近 40 轮 + 摘要 |

`/api/ask`、`/api/stream`、`/api/orchestrate`、`/api/diagnose`、`/api/create` 都接收 `session_id`；首次提问时服务端用 `ensure_session()` 自动登记，并把首个问题前 24 字当标题。

### 记忆窗口

- 每轮问答写进 `turns`（`data/agent_memory.sqlite3`）：`session_id / role / content / gate / created_at`。
- 拼提示词时 = **摘要（如果有）+ 最近 6 轮**（`HISTORY_LIMIT`，助手回答截断 600 字），见 `Memory.to_messages()`。
- 超过 `MC_RAG_COMPRESS_AFTER`（默认 12）轮，回答结束后起一个后台线程把更早的对话压成"3 句以内摘要"，写进 `sessions.summary`，下一轮就以 system 消息注入。压缩失败只 `logger.debug`，绝不影响正常回答；压缩期间也不阻塞请求。
- 老 turns 不删（留审计/回放用），只是不再进提示词——这就是"记忆窗口"的边界。

### 并发模型：线程池，不是 asyncio

- `ThreadingHTTPServer` 一请求一线程：`daemon_threads=True`（主进程退出不等长连接）、`allow_reuse_address=True`、`request_queue_size=128`（默认 5 太容易 `Connection refused`）。
- **SSE 会一直占住一个线程直到答完**，所以并发上限 ≈ 能同时开多少线程，不是单线程 async。本机几十路没问题；要上百路长连接得换 ASGI（FastAPI + uvicorn）或把流式改成轮询。
- 三层限流兜底（全局 180/分、单用户 40/分、单 IP 12/分），防止一个循环脚本把模型额度烧光。
- 已知不足：线程数没有硬上限（靠限流当闸）、没有做优雅停机时等待在跑的回答、压缩与回答共用同一个 sqlite（有 WAL，锁冲突概率低但非零）。

### 前端

左下角「会话 / 新对话」：

- 「会话」拉开抽屉：标题、`N 轮 · 几分钟前`，当前会话高亮；点标题切换（回放历史气泡），`改名` / `删除` 在 hover 时出现。
- 「新对话」立刻开一条空对话并把 id 换掉；旧对话还在列表里。
- 页脚保留 `session: xxxxxxxx` 前 8 位，方便对照日志。

## 服务端：线程版（8090）与 ASGI 版（8091）

两套入口，**同一份路由**：`agent/server.py` 里那 30 多个接口（问答 / SSE / 排障 / 创作 / 会话 / 登录 / 论坛 / 上传 / 审核 / 浮窗）都没有复制第二份。

```bash
# 线程版（默认，简单直接，适合本机演示）
python -m agent.server                     # 8090

# ASGI 版（uvicorn + 有界并发 + 优雅停机）
python -m agent.asgi_app                   # 8091
MC_RAG_ASGI_THREADS=64 python -m agent.asgi_app

# 整条栈，Agent 用 ASGI 版顶替
python scripts/start_stack.py --asgi
```

### 怎么做到的：适配层，不是重写

`agent/asgi_app.py` 把一个 ASGI 请求翻译成"一次 `BaseHTTPRequestHandler` 调用"：

- 请求体 → `BytesIO`；请求头 → `email.message.Message`；`client_address` 取自 `request.client`；
- Handler 的 `send_response / send_header / end_headers / wfile.write` 全部转给 `_Collector`，响应攒完再一次性交给 Starlette；
- 普通请求走 `anyio.to_thread.run_sync` + `CapacityLimiter`（`MC_RAG_ASGI_THREADS`，默认 64），超了就排队而不是继续开线程；
- `/api/stream` 例外：handler 在线程里跑，每段字节 `loop.call_soon_threadsafe` 塞进 `asyncio.Queue`，async generator 逐段 yield 给 `StreamingResponse`。

### 对齐检查：15/15

```bash
python scripts/test_asgi_parity.py          # 逐条对比 8090 与 8091
```

覆盖 health / notice / ratelimit / avatars / forum-meta / posts / auth-me / logcheck×2 / sessions×2 / login 失败 / ask 空文本 / ask 命中 / SSE 事件序列。易变字段（时间、随机 id、计数、模型原文）在比较前抹平；两侧状态码与 JSON 结构一致。

三个必须踩的坑（都在第一版复现过）：

1. **响应头混进正文**。只接管 `wfile` 不够：`BaseHTTPRequestHandler.send_response()` 会把状态行攒进 `_headers_buffer`，`end_headers()` 时 flush 到 `wfile`。结果是客户端收到 `HTTP/1.0 200 OK…{"ok": true…}`。必须连 `send_response/send_header/end_headers` 一起覆盖。
2. **`requestline` 不存在**。`send_response` 内部会调 `log_request`，它要读 `self.requestline` → `AttributeError`。手工装配时补上，`log_request` 覆写成空。
3. **Starlette 1.7 去掉了 `on_startup`**。`Starlette(routes=..., on_startup=[...])` 直接 `TypeError`；改用 lifespan 或干脆在模块级记日志。

### 并发实测（同一台机器，限流关闭，暖机后）

| 场景 | 线程版 8090 | ASGI 8091 |
| --- | --- | --- |
| `/api/ask` ×16 并发 | wall 0.60 s，qps 26.7，p50 417 ms，p95 585 ms | wall 0.41 s，qps 39.5，p50 214 ms，p95 402 ms |
| `/api/stream` ×6 并发（整段） | wall 2.48 s，p50 1948 ms | wall 2.40 s，p50 2020 ms |
| `/api/stream` ×6 并发（首字节） | p50 267 ms | p50 294 ms |

复现：`python scripts/bench_http.py --n 16 --m 6`。

结论要说得实在一点：

- **吞吐基本持平**。问答是同步阻塞的（Milvus + 模型 HTTP 调用），换成 ASGI 不会让模型变快；`/api/ask` 那 0.6→0.4 s 主要来自 uvicorn 的 keep-alive 与连接复用，不是并发模型。
- **流式互不阻塞**两边都做到（6 路并发，首字节都在 0.3 s 内），因为都是"每请求一个线程"。
- **ASGI 版真正赚到的是运维性质**：有界并发（超了排队，而不是线程数失控）、优雅停机、keep-alive、单进程被 uvicorn 托管、以后要把模型调用换成 `httpx.AsyncClient` 时有地方落。
- **冷启动会抖**：8091 刚起来就跑 6 路并发，客户端懒加载（Milvus/embedding 客户端）会在锁上排队，第一整段能到 4 s；暖机后与线程版一致。这点在演示前先发一发预热请求即可。

### 首页"继续上次话题"

`agent/page.py` 加载会话列表后，取**最近一条有内容、且不是当前会话**的记录，在示例卡下面显示一行：

> 上次聊到 **工业时代2的电力怎么存？** 1 轮 · 1 分钟前 ｜ 继续

点「继续」走 `openSession(id)`：拉 `/api/sessions/<id>/history` 把最近 40 轮回放到对话区，并把本地 `mcrag_session` 切过去。没有历史（或当前会话就是最新的）时这一行不显示，不占版面。

### 异步化第一步：流式回答不再占线程（`agent/async_llm.py`）

原来 8091 的 `/api/stream` 只是把线程版的 SSE 搬进 ASGI：检索、拼上下文、生成全在 worker 线程里跑，流式输出靠"线程写队列、协程读队列"，本质上还是一路一个线程。

现在流式这条路走原生异步：

| 环节 | 之前 | 现在 |
| --- | --- | --- |
| 检索 + 拼上下文 | worker 线程（`run_sync`） | 仍然 worker 线程（检索是同步库，几毫秒） |
| 调模型 + 逐 token 下发 | worker 线程阻塞，边写边抛队列 | `httpx.AsyncClient` 流式读取，**不占线程** |
| 记账（落记忆、压缩、统计） | 同一线程 | 回到 worker 线程 |

- 新增 `agent/async_llm.py`：`AsyncChat` 复用 `agent.config` 的 provider/model/key，内部用 `httpx.AsyncClient`（`limits=max_connections=64`）走 OpenAI 兼容接口；`chat_text()` 一次性取回，`stream_text_with_usage()` 用 `stream=True` + `stream_options.include_usage` 逐行解析，yield `delta` 与最后一条 `usage`。
- `agent/asgi_app.py` 的 `/api/stream` 默认走 `_async_stream()`（`MC_RAG_ASYNC_STREAM=0` 可退回线程版）：先校验会话归属 → 线程里跑检索拿到 prompt → 先发 `meta`（gate / 置信度 / 来源 / trace）→ 逐 token 发 `delta` → `done` 带 `elapsed_ms` 与 usage。响应头补了 `Cache-Control: no-store` 与 `X-Accel-Buffering: no`（反代不缓冲）。
- `/api/health` 多了一个 `threads` 字段（`threading.active_count()`），并发压测时用它看线程怎么涨——**注意它是"线程总数"不是"忙着的线程数"**，线程池把线程留着不回收，所以异步版结束后线程数不回落。

实测（限流关，问题带随机后缀避免命中缓存）：

```bash
python scripts/bench_http.py --n 16 --m 12      # ask×16 + stream×12
python scripts/watch_threads.py --base http://127.0.0.1:8090 --n 20
python scripts/watch_threads.py --base http://127.0.0.1:8091 --n 20
```

| 场景 | 线程版 8090 | 异步版 8091 |
| --- | --- | --- |
| ask×16（暖机） | wall 0.98 s · qps 16.3 · p50 806 ms | wall 0.98 s · qps 16.3 · p50 808 ms |
| stream×12 整段 | 7.29 s · p50 6.10 s | 7.38 s · p50 6.80 s |
| stream×12 首字节 | p50 4.25 s | p50 4.78 s |
| 10 路 SSE 线程数 | 2 → 平均 9.0 / 峰值 12 → 结束 2 | 3 → 平均 12.6 / 峰值 13 → 结束 13 |
| 20 路 SSE 线程数 | 2 → 平均 18.7 / 峰值 22 → 结束 2 | 3 → 平均 23.0 / 峰值 23 → 结束 23 |

结论（不吹）：

1. **当前规模下吞吐没有差别**，因为瓶颈是上游模型（12 路时首字节要 4.2–4.8 s，两边一样）。
2. 线程版线程数随并发线性涨、结束就回落；异步版连接不占线程，但**线程池里的工作线程会留着**，所以"总数"看着更高。要更干净的证据得用"慢模型桩"（把模型换成固定延时/固定 token 数的本地假服务）再测，这一轮没做。
3. 异步化真正的收益是"生成期间连接不绑定线程"，这是后面把并发抬到上百路的前提；眼下更值得做的仍是把 embedding/Milvus 查询也换成异步，让 `/api/ask` 的检索阶段同样不占线程。

### 并发曲线：用固定延时假模型量出来的差别

接真模型时两边几乎一样，因为瓶颈在上游排队；换成"每个 token 固定 50 ms、共 40 个 token"的桩子（`scripts/fake_llm.py`），才看得出服务端差异：

```powershell
# 1) 起假模型桩（8199）
python scripts/fake_llm.py --port 8199 --tokens 40 --delay 0.05
# 2) 两个服务端都指向它（注意前缀是 MC_AGENT_）
$env:MC_AGENT_LLM_BASE_URL='http://127.0.0.1:8199/v1'
# 3) 压测（限流要关，否则会拿到一堆 429）
$env:MC_RAG_RL_GLOBAL='0'; $env:MC_RAG_RL_USER='0'; $env:MC_RAG_RL_IP='0'
python scripts/bench_concurrency.py --levels 5,10,20,40
```

实测（同一台机器，桩子 2.0 s/次）：

| 服务端 | 并发 | 成功 | wall(s) | qps | TTFT p50(s) | TTFT p95(s) | 整段 p50(s) | 线程平均 | 线程峰值 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 线程版 8090 | 5 | 5 | 2.60 | 1.93 | 0.58 | 0.61 | 2.56 | 6.9 | 7 |
| ASGI 8091 | 5 | 5 | 2.36 | 2.12 | **0.34** | 0.38 | 2.33 | 7.0 | 7 |
| 线程版 8090 | 10 | 10 | 2.80 | 3.57 | 0.73 | 0.80 | 2.71 | 11.6 | 12 |
| ASGI 8091 | 10 | 10 | 2.42 | 4.13 | **0.38** | 0.44 | 2.36 | 10.9 | 11 |
| 线程版 8090 | 20 | 20 | 3.28 | 6.10 | 1.15 | 1.29 | 3.13 | 20.0 | 22 |
| ASGI 8091 | 20 | 20 | 3.09 | 6.47 | **0.55** | 1.11 | 2.54 | 21.0 | 21 |
| 线程版 8090 | 40 | 40 | 4.00 | 10.00 | 1.50 | 1.99 | 3.50 | 35.8 | 42 |
| ASGI 8091 | 40 | 40 | 3.56 | **11.23** | **1.13** | 1.55 | **3.14** | 34.5 | 35 |

读法：

1. **首字节（TTFT）差得最明显**：40 路并发时 1.13 s vs 1.50 s，20 路时 0.55 s vs 1.15 s。原因很直接——线程版每个请求要抢一个线程，ASGI 版的检索与生成都在事件循环里，先手就快。
2. **吞吐在 40 路时 +12%**，整段 p50 从 3.50 s 降到 3.14 s；低并发时两边差不多（本来就是桩子在决定节奏）。
3. **线程数两边都在涨**，因为检索预取之外的步骤（FQA 查询、拼上下文、写记忆）还在 worker 线程里跑，线程池也跟着涨到 30 多。要让线程曲线彻底分开，下一步得把这些也搬进事件循环（或给 `anyio` 设上限、让排队显式化）。

坑：压测请求的 `session_id` **必须唯一**，否则第二轮会撞上一轮的会话（属于另一个匿名身份），服务端会正确地返回 403——第一版脚本就栽在这，全场 403。

## 异步化第二步：FQA 与记忆搬出线程，并给流式加上背压

第一步（b81–b84）把生成换成了 `httpx.AsyncClient`，但每次问答还有两处会借线程：FQA 查询（embedding + Milvus）和记忆落库。这一步把它们也搬走，并补上"并发满了怎么办"。

### FQA 与 RAG 并发预取

`agent/async_retrieval.py` 新增 `fqa_lookup(question, threshold=None)`：一次 embedding + 一次 Milvus 查询，命中返回与 `retrieve.fqa.FqaHit` 同构的 dict，未命中返回 `None`。

流式入口把两路一起发出去：

```python
fqa_task = asyncio.ensure_future(async_retrieval.fqa_lookup(question))
rag_task = asyncio.ensure_future(async_retrieval.retrieve(question, _retrieval_options(top_k)))
fqa_hit, hits = await asyncio.gather(fqa_task, rag_task)
```

命中 FQA 时 RAG 那份结果直接丢掉——反正只用一次检索的时间（60–80 ms），比"先查 FQA 再决定要不要检索"少一轮往返。`QAAgent.run(..., fqa_hit=...)` 收到就跳过图里的 `guard_fqa` 网络调用（`_fqa_ready` 标记 + `FqaHit(**raw)` 还原）。

实测（`/api/stream`，热态）：FQA 命中 **TTFT 0.17–0.50 s**（原来是 0.9 s 前后），RAG 路径 TTFT 0.21–0.32 s。

### 记忆落库改成单写线程

`agent/memorywriter.py`：一个常驻线程 + `queue.Queue`。请求侧只 `submit(fn, *args)`（微秒级），不借线程也不等落盘；队列保证 sqlite 只有一个写者，比 40 个线程抢一把写锁更快。

配套两个细节：

- `/api/sessions` 在列会话前 `writer().flush(2.0)`，保证"刚问完就能在列表里看到"（否则前端拉列表可能读到旧数据）。
- 写失败只记 `failed` 计数 + 警告日志，不影响用户已经看到的回答。

### 指标与背压

- `agent/metrics.py`：`asgi_inflight` / `streams_inflight` / `asks_inflight` 及各自峰值、`thread_limited`、`stream_rejected`，都在 `/api/health.metrics` 里；ASGI 另开 `GET /api/asgi-stats` 暴露 `anyio` 线程池的 `borrowed / total / waiting`。
- 线程池上限：`MC_RAG_ASGI_THREADS`，默认从 64 降到 **32**；超出排队而不是无限开线程。
- 流式上限：`MC_RAG_MAX_STREAMS`，默认 32；超了立刻 `503` + SSE 里一条 `{"type":"error","code":"too_many_streams"}`，不排队（长连接排队体验更差）。

```
$ python scripts/test_stream_limit.py http://127.0.0.1:8093 3   # MAX_STREAMS=1
503 0.22 s data: {"type": "error", "error": "并发流式连接已满，请稍后再试", "code": "too_many_streams"}
200 2.61 s data: {"type": "meta", "gate": "rag", ...
503 0.23 s data: {"type": "error", "error": "并发流式连接已满，请稍后再试", "code": "too_many_streams"}
```

准入判断和计数之间**不能有 `await`**——第一版把计数放在生成器里，3 个并发请求会一起通过检查，全部 200。

### 40 路并发：线程到底还占不占

假模型桩（每次固定 2 s）、限流关闭、40 路流式、问题走闲聊分支（不检索，只测生成）：

| 服务端 | 成功 | wall | 整段 p50 | 线程占用（平均 / 峰值） |
| --- | --- | --- | --- | --- |
| 线程版 8095 | 40/40 | 3.13 s | 2.64 s | 线程数 **36.0 / 42** |
| ASGI 8094 | 40/40 | 3.64 s | 2.81 s | 借出线程 **0.6 / 8** |

线程版每条流从头到尾占一个线程；ASGI 只在构图那几毫秒借一下，均值 0.6。整段耗时反而略慢 0.5 s，原因是 40 条流同时挂在事件循环上，假桩的逐 token 计时抖动被放大——不是回调阻塞。

复测（把 anyio 默认线程上限也用 lifespan 压到 `MC_RAG_ASGI_THREADS=32` 之后，40 路仍全成功）：借出线程 **平均 1.7 / 峰值 21**，线程版 **36.1 / 42**，wall 4.06 s vs 3.98 s。anyio 默认 limiter 是 40，不改的话 `to_thread.run_sync` 会绕过 32 这个上限。

### 顺手修的一个真 bug

流式响应之前**没有 `Set-Cookie`**：匿名用户每提一个问题都会被当成新访客（`_owner()` 生成新 UUID），记忆散在几十个 owner 上，`/api/sessions` 永远是空的。现在 `_async_stream` 解析出 `cookie` 后一并写进响应头（`Cache-Control: no-store` 那一组），`GET /api/sessions` 立刻能看到刚问的那一轮。

## 对外访问：让局域网里的人能连上

默认所有服务都只监听 `127.0.0.1`，本机之外连不上。要对外，一条命令：

```bash
python scripts/start_stack.py --public      # 监听 0.0.0.0 + 强制登录 + Redis 限流
python scripts/public_check.py              # 打印本机 IP、开关状态、防火墙规则、健康检查
```

`--public` 只改 Agent 进程（默认 8091），**模型服务（8100–8103）和 MySQL/Milvus 仍然只听本机**——别人要连的只有这一个入口。

### 还差一步：防火墙

这一步需要**管理员权限**，当前会话不是管理员，所以留给你在"管理员 PowerShell"里跑一次（只需一次）：

```powershell
netsh advfirewall firewall add rule name="MC_RAG-Agent-8091" dir=in action=allow protocol=TCP localport=8091
```

跑完 `python scripts/public_check.py` 里那行 `防火墙规则 MC_RAG-Agent-8091: missing` 会变成 `present`。

### 四个开关（`--public` 会设前三个）

| 变量 | 作用 | 默认 |
|---|---|---|
| `MC_AGENT_HOST` | 监听地址 | `127.0.0.1` |
| `MC_RAG_REQUIRE_LOGIN` | 调模型的接口必须登录（匿名只能看帖子/健康检查/日志判型） | 关 |
| `MC_RAG_TRUST_PROXY` | 信反代的 `X-Forwarded-For` / `X-Forwarded-Proto` | 关 |
| `MC_RAG_RL_BACKEND=redis` | 限流计数放 Redis，多进程共享 | `memory` |
| `MC_RAG_COOKIE_SECURE` | Cookie 强制带 `Secure`（HTTPS 才开） | 关 |

反代（Caddy）：

```caddyfile
mcrag.example.com {
    reverse_proxy 127.0.0.1:8091
}
```

nginx 片段：

```nginx
location / {
    proxy_pass http://127.0.0.1:8091;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;          # SSE 必须关缓冲
    proxy_read_timeout 300s;
}
```

开了反代就别再暴露 8091 端口本身，只放行 443。反代带 `X-Forwarded-Proto: https` 时，Cookie 会自动加 `Secure`（不用手动开 `MC_RAG_COOKIE_SECURE`）。

### 自签证书（没有域名时）

代码支持直接起 HTTPS：`MC_RAG_TLS_CERT` / `MC_RAG_TLS_KEY` 指向 PEM 文件即可，uvicorn 会用它。

```bash
openssl req -x509 -newkey rsa:2048 -keyout cert.pem -out cert.pem.key -days 365 -nodes \
  -subj "/CN=MC_RAG" -addext "subjectAltName=IP:192.168.46.75,IP:127.0.0.1,DNS:localhost"
```

> 这条命令我没有替你执行：写入私钥文件被本机安全策略拦下了（`data\tls\key.pem` 命中"敏感路径"）。自签证书本来就该你自己生成、自己保管。

### 上线前必须做的（已做 / 待你确认）

- [x] **默认密码已重置**：`admin` / `tester` 的新密码在 `data/credentials.local.txt`（已加进 `.gitignore`，不进仓库），旧密码作废、旧登录态全部失效。
- [x] **强制登录**：匿名调 `/api/ask` 返回 `401 login_required`。
- [x] **限流跨进程**：`MC_RAG_RL_BACKEND=redis`，两个进程共用同一份计数（实测见下）。
- [x] **Cookie 安全属性**：`HttpOnly` 一直在；`Secure` 随 `X-Forwarded-Proto: https` 自动加。
- [ ] **HTTPS**：二选一——反代（推荐）或自签证书。
- [ ] **别映射数据库端口**：3307/19530/6379 只留容器内部，宿主机映射现在只为本地调试。
- [ ] `/dev/login` 只在 `MC_RAG_DEV_AUTO_LOGIN=1` 时存在，对外部部署不要开。

### 实测

`python scripts/test_external.py --base http://192.168.46.75:8091 --username admin --password '...' --expect-login-required`：

```
PASS  健康检查可匿名访问        200 ok=True
PASS  匿名调用模型接口被拦      401 login_required
PASS  登录成功                 200 cookie=有
PASS  登录 Cookie 是 HttpOnly   token=...; Path=/; HttpOnly; SameSite=Lax
PASS  登录后能取到自己          200 admin
PASS  登录后能问答              200 gate=fqa
PASS  限流接口可读              200 backend=redis
PASS  管理员接口受保护          200 role=None
8/8 通过
```

反代 Cookie 探测（`scripts/probe_secure_cookie.py`）：不带转发头拿到的是普通 Cookie；带 `X-Forwarded-Proto: https` 时变成 `...; Secure`。

Redis 跨进程限流（`scripts/test_redis_shared_limit.py`，ip 限额 2）：

```
A 第 1 次：(200, ok)
A 第 2 次：(200, ok)
A 第 3 次：(429, ip)
B 第 1 次：(429, ip)   ← 另一个进程，接着 A 的计数
```

### 这方案还挡不住什么

- **没有 WAF / CC 防护**：限流是按 IP、用户、全局三层 60 秒窗口，挡得住脚本刷，挡不住分布式慢速攻击。
- **同局域网才能直连**：要给外网用，得在路由器做端口映射，或者上内网穿透（frp / cloudflared）——那一步涉及你家网络，我没动。
- **单机单进程**：Redis 让限流可共享，但会话记忆、指标仍是进程内的；要横向扩多副本，得把 `agent_memory` 也搬到 MySQL。


---

## 重启（明天回来照这个顺序）

`powershell
cd D:\work\MC_RAG
# 1) 三库（MySQL / Redis / Milvus / etcd / MinIO）
docker compose -f deploy\docker-compose.yml start
docker ps                      # 五个都 healthy 再往下
# 2) 模型服务 + Agent（对外就加 --public）
python scripts/start_stack.py            # 本机：http://127.0.0.1:8091
# python scripts/start_stack.py --public # 对外：0.0.0.0 + 强制登录 + Redis 限流
python scripts/start_stack.py --status   # 七个服务逐行看健康
`

停止（就是刚才做的）：

`powershell
python scripts/start_stack.py --stop
docker compose -f deploy\docker-compose.yml stop
`

账号：data/credentials.local.txt（dmin / 	ester，旧默认密码已作废）。

---

## 登录闸门：对外模式下"先登录，再开工"（2026-11-17）

`--public` 启动后，未登录的人只能看到一张登录卡：

- **页面层**：`/api/health` 的 `config.require_login` 为真且 `/api/auth/me` 未登录时，
  首页盖一层 `#gate`（用户名 / 密码 / 登录 / 注册），登录成功后自动收起并加载会话；
  退出登录会重新盖上。
- **接口层**：`/api/ask`、`/api/stream`、`/api/orchestrate`、`/api/create`、`/api/diagnose`、
  `/api/loop`、`/api/posts` 一律先过 `_rate_guard()` → 未登录 `401 login_required`。
- 仍可匿名访问的只剩：`/api/health`、`/api/notice`、`/api/auth/*`（登录注册要用）、
  `/api/logcheck`（纯正则判型，不调模型）。

**修掉的一个真漏洞**：ASGI 版的 `/api/stream` 走的是独立的 `_async_stream()`，
完全绕开 `Handler.do_POST`，所以之前"匿名不能调模型接口"只对 `/api/ask` 成立，
流式问答照样能用。现在闸门在 `_async_stream` 入口也过一次（`gate_probe._rate_guard()`），
未登录直接返回 401 JSON 而不是 SSE。

回归脚本：`python scripts/test_public_gate.py --base http://<局域网IP>:8091 --password '<管理员密码>'`
覆盖 13 项（health 暴露开关、页面带闸门、4 个匿名接口 401、登录、3 条招呼语走模板、编排器同规则、带问题的招呼不被吞）。

## 招呼语模板：招呼/感谢/道别/自我介绍不调模型（2026-11-17）

`agent/smalltalk.py` 是问答链最前面的一道闸门：命中就套模板返回，**不查库、不调模型**。

| 类别 | 命中示例 | 说明 |
|---|---|---|
| greeting | 你好 / 您好 / 嗨 / hi / 在吗 / 早上好 / 晚上好 | 顺带介绍能做什么 |
| thanks | 谢谢 / 多谢啦 / thx / 感谢 | 一句话收尾 |
| farewell | 再见 / 拜拜 / 晚安 / 下次见 | 提醒存档备份 |
| identity | 你是谁 / 你叫什么名字 / 介绍一下你自己 | 说明知识库与引用机制 |
| capability | 你能做什么 / 有什么功能 / 帮助 | 四类能力清单 |

规则是"整段完整匹配"而不是子串匹配，所以：

- `你好，红石中继器怎么调延迟？` → **不命中**，照常走检索（实测 `gate=rag`）；
- `谢谢，刷怪笼怎么让怪物持续刷新` → 不命中；
- `谢谢，再见` → 命中（主模板 + 补一句道别）；
- 单句超过 30 字、含 Minecraft 术语、或某一段切分后对不上 → 一律放行给正常链路。

两处接入，覆盖全部入口：`agent/agents/qa.py` 的 `guard_smalltalk` 节点（问答/自动路由里的 qa 分支）
与 `agent/orchestrator.py` 的 `run()` 开头（智能助手主支线）。实测耗时 **86–128 ms**、`total_tokens=0`。

## 反向代理 HTTPS（Caddy，默认不启动）

工作台自己只监听 HTTP。要给别人一个 `https://` 地址，就用一层 Caddy 反代：

```
浏览器 --https:8443--> Caddy --http--> 127.0.0.1:8091 (ASGI)
```

选 Caddy 的原因：证书由它的 `tls internal` 自己签发和托管，仓库里不需要出现任何私钥文件（之前用 openssl 手写 `key.pem` 被本机安全策略拦过）。

### 启动

```powershell
# 1) 后端（对外模式：要求登录 + 信任反代 + Redis 限流）
python scripts/start_stack.py --public

# 2) 反代（会打印本机所有可访问地址）
python scripts/start_proxy.py

# 看状态 / 停掉
python scripts/start_proxy.py --status
python scripts/start_proxy.py --stop
```

停止后端口立刻释放，**没有任何自启动项**——不开就是不开。

### 首次访问的证书提示

证书是 Caddy 内置 CA 签的，浏览器第一次会警告"证书不受信任"：

- 图省事：点「继续访问」；
- 想彻底消掉：管理员身份执行一次 `deploy\bin\caddy.exe trust`，把内部 CA 装进系统信任库。

### 实测（`scripts/test_proxy.py`）

```
PASS  代理可达 /api/health                status=200
PASS  health.config.require_login=True    True
PASS  首页可打开                           status=200 bytes=97646
PASS  匿名提问被拦（401 login_required）    status=401 error=login_required
PASS  登录成功                             status=200
PASS  Cookie 带 Secure                    mcrag_token=...; Path=/; HttpOnly; SameSite=Lax; Secure
PASS  Cookie 带 HttpOnly
PASS  登录后流式问答可用                    status=200 gate=rag
PASS  SSE 事件是逐条到的（未被缓冲）         delta=218 首字节 443ms 整段 1939ms
PASS  首字节没有拖到整段结束                 首字节 443ms / 整段 1939ms
10 通过 / 0 失败
```

`Cookie` 上出现 `Secure` 是关键——说明 Caddy 传的 `X-Forwarded-Proto: https` 被后端认到了（`agent/server.py` 的 `_cookie_secure()`）。换成普通 HTTP 访问时这个标记会自动消失，所以同一个后端在局域网 HTTP 和 HTTPS 下都能用。

### 两个必须知道的细节

1. **地址要写进证书**。Caddyfile 里的站点地址是 `https://{$MC_RAG_PROXY_ADDRS}`，由 `scripts/start_proxy.py` 启动时把本机 IPv4 填进去。如果写成空的 `https://:8443`，Caddy 不知道该签给谁，握手直接报
   `SSLError: TLSV1_ALERT_INTERNAL_ERROR`。
2. **DHCP 换地址要重启代理**。本机地址会变（这两天见过 `192.168.46.75`、`10.254.5.174`、`10.254.2.148`），换网卡或重连后重跑一次 `start_proxy.py` 即可让新地址进证书；旧地址的连接仍会被 SNI 兜底证书接住，只是浏览器多一条警告。

### 想放到公网

反代只是把"HTTPS 入口"补齐了，**真正要让外网连进来还差路由器端口映射**（把公网 8443 转到这台机的 8443）。这一步只能在路由器后台做。放公网前务必：

- 只映射 8443，不要映射 8090/8091/8080/8100–8103 和三个数据库端口；
- 保持 `--public`（强制登录 + 限流）；
- 定期换 `data/credentials.local.txt` 里的密码；
- 有条件的话把 `MC_RAG_RL_BACKEND=redis` 保持打开，限流才能跨进程一致。
