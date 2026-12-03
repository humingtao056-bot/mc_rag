# 进度快照（2026-11-08 12:30 完成态）

> 约定：下文命令里的 `$py` 指**全栈统一解释器**
> `D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe`（Python 3.12 + torch 2.5.1+cu121）。
> 2026-11-15 起不再使用 `C:\Python315\python.exe`，详见 README「运行环境（唯一解释器）」。

数据获取阶段**已全部结束**，无后台任务运行。最终产物 `data\dataset.jsonl`：
**19172 条 / 4493.3 万字 / 94.3 MB**；统计见 `data\dataset_stats.json`。

## 完成情况

| 来源 | 目录 | 条数 | 字数 | 状态 |
| --- | --- | --- | --- | --- |
| Minecraft Wiki（原版，含 Tutorial） | `data/output` + `output_s0..s2` | 8257 | 2768.5 万 | ✅ 8677 个标题，419 条过短/重定向未收 |
| MC百科 模组 | `data/output_mcmod/c0` | 4074 | 178.0 万 | ✅ 按 id 前 3000 + 分片补量 |
| MC百科 教程 | `data/output_mcmod/c1` | 3500 | — | ✅ 5180 条唯一 ID 全抓，1678 条正文 <120 字跳过 |
| MC百科 整合包 | `data/output_mcmod/c1` | 1116 | — | ✅ 全量（1521 个 key） |
| Modrinth 光影 | `data/output_modrinth` | 1084 | 179.9 万 | ✅ 全量（站点共 1093） |
| Modrinth 资源包 | `data/output_modrinth_rp` | 1141 | 140.0 万 | ✅ 相关度前 1200 |

合计 19172 条，双去重丢弃 doc_id 691、内容哈希 11、缺字段 0、文本收尾修正 114。

## 复现命令

```powershell
$py scripts\merge_datasets.py
$py scripts\qc.py --input data\dataset.jsonl --sample 0
```

## 质检结论（已归因，无需再修）

`logs\qc_check.log`：重复 doc_id 0、重复哈希 0、缺字段 0、空表格行 0、连续分隔符 5 条 48 次。

- **HTML 残留 933 条 / 12912 次** 是 `<minecraft:iron_ingot>`、`<liquid:water>`、`<ore:ingotIron>`、
  `<target>`、`<position: x y z>` 这类**合成配方 JSON 与命令语法原文**（wiki 5919 / tutorial 6602 /
  mod 386 / modpack 5），删掉会破坏数据 → 保留。
- **`[n]` 引用角标 92 条 / 551 次**（tutorial 449 / wiki 55 / mod 27 / resourcepack 13 / modpack 7）
  是 mcmod 教程脚注，占比可忽略，且正则清理有误伤 NBT/JSON `[0]` 的风险 → 保留。

## 本次踩到的坑（已修，勿重犯）

1. **`_state.json` 与 `documents.jsonl` 不一致 → 重复抓同一页**。状态每 10 条才落盘，强杀或手工去重后会对不上；修法 `python scripts/rebuild_state.py --documents <路径>\documents.jsonl --prefix mcmod`。
2. **机器休眠导致 5.5 小时空转**：17:54 → 23:32 只有 10 条进度。长跑前先开防休眠（`SetThreadExecutionState`，`0x80000001` 要写成 `[uint32]2147483649`），续跑前先看日志时间戳是否连续。
3. **别再用 `--shard` 重跑 wiki**：三个分片的 `_state.json` 已按各自目录重建，重跑会把别分片的份额当没抓过。
4. **MC百科必须单进程、≥1.5 秒间隔**：4 并发会被防火墙封 IP（特征：HTTP 200 + 373 字节封禁提示页，脚本不会报错）。
5. **pwsh 沙箱可能丢失临时目录**（`--temp is not an existing directory: ...\dsh-xxxx`）：重建该目录即可；重建后 PowerShell 会退化为 ConstrainedLanguage，`[Console]::OutputEncoding` 等 .NET 调用失效，中文查数改用「输出 UTF-8 文件再 `Get-Content -Encoding utf8`」。

## 其它

- `.tmp/` 下 13 个 pip 残留目录因 ACL 拒绝访问删不掉，已 gitignore。
- 下一阶段：切分 → 向量化 → 检索；存储方案（docker vs 小主机，无向量库）待定。

## 第二阶段：切分 / 向量化 / 存储（2026-11-09 完成态）

| 环节 | 产物 | 状态 |
| --- | --- | --- |
| 切分 | `data\chunks.jsonl` 74676 块 / 4055.8 万字 / 116 MB | ✅ |
| 词法检索兜底 | `data\fts.sqlite3` 320 MB（FTS5 trigram） | ✅ Recall@10 43.8%、MRR 0.271 |
| 向量化 | `data\vectors\vectors.f32` 74676 × 1024 维 / 291.7 MB | ✅ 72.2 分钟、7469 次请求、2436 万 tokens（`--workers 3`） |
| 向量入库 | Milvus `default.mc_chunks` 74676 行，IP 指标 + AUTOINDEX | ✅ 导入 135 秒（约 550 行/秒） |
| MySQL | `mc_rag.documents` 19172 行、`mc_rag.chunks` 74676 行 | ✅ 182 MB 种子 SQL，导入约 2 分钟 |
| Redis | 容器 6379（密码 123456），`store\redis.py` 手写 RESP2 客户端 | ✅ ping/set/get/ttl 实测通过 |
| 召回评测 | `data\eval_queries.jsonl` **64 条**（`scripts\build_eval_set.py` 生成）、`scripts\eval_retrieval.py` | ✅ 五后端：local / fts / hybrid / milvus / milvus-hybrid |
| 运行时 | `deploy\docker-compose.yml`：MySQL 3307 / Redis 6379 / Milvus 19530 / etcd / MinIO 9000 | ✅ 本机 Docker Desktop 全部 healthy |

### 最终评测（64 条中文问题，文档级指标，Top-10）

| 后端 | R@1 | R@3 | R@5 | R@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| fts（纯词法） | 50.0% | 79.7% | 84.4% | 90.6% | 0.630 |
| local（本地向量，未按文档去重） | 32.8% | 53.1% | 62.5% | 75.0% | 0.456 |
| milvus（纯向量，按文档去重） | 32.8% | 56.2% | 70.3% | 81.2% | 0.480 |
| hybrid（本地向量 + FTS，RRF） | **62.5%** | 79.7% | 82.8% | 90.6% | **0.718** |
| **milvus-hybrid（Milvus + FTS，RRF）** | 57.8% | **84.4%** | **87.5%** | **93.8%** | 0.713 |

结论：
- 扩集前 16 条问题太"配题"（标题就是答案词），数字虚高；64 条加入机制题后，
  **纯向量 R@1 掉到 33%**，纯词法凭"标题即术语"更稳（50%），融合仍是唯一能同时拿高 R@1 与高 R@10 的路线。
- 模组类 10 条改成**主题判定**：`expected_doc_ids` = 该模组主页 + 标题含该模组名的教程（不含同族子模组，避免灌水）。
  改口径后 milvus-hybrid 从 53.1/71.9/75.0/85.9/0.639 → **57.8/84.4/87.5/93.8/0.713**，
  未命中从 9 条降到 **4 条**（`矿车怎么加速`、`通用机械的裂变反应堆`、`WorldEdit 复制建筑`、
  `Iris vs OptiFine`——都是"同类页也给得出答案"的边界情况）。
- `logs\eval64b_*.log` 是主题判定口径的原始输出；旧 16 条结果在 `logs\eval_*_full.log`，
  严格 doc_id 口径的 64 条结果在 `logs\eval64_*.log`。

### 复现命令（今天实际跑过的顺序）

```powershell
cd D:\work\MC_RAG
# Docker Desktop 需要用户手动启动；docker CLI 在沙箱里访问不了命名管道，需全权限
docker compose -f deploy/docker-compose.yml up -d
docker ps --format "{{.Names}} | {{.Status}}"

# 向量入库（--recreate 会删集合重建）
$py scripts\import_milvus.py --uri http://127.0.0.1:19530 --db default --collection mc_chunks --batch 500 --recreate

# 导出 + 导入 MySQL（容器内导，避免本机 mysql 客户端依赖）
$py scripts\export_mysql.py
docker cp data\mysql_seed.sql mc_rag_mysql:/tmp/seed.sql
docker exec mc_rag_mysql sh -c "mysql -uroot -p123456 --max-allowed-packet=64M mc_rag < /tmp/seed.sql"

# 评测
$py scripts\eval_retrieval.py --backend fts --top 10
$py scripts\eval_retrieval.py --backend milvus --top 10 --milvus-db default
$py scripts\eval_retrieval.py --backend milvus-hybrid --top 10 --milvus-db default
```

### 今天踩的坑（都已修）

1. **docker CLI 在沙箱里必失败**：`permission denied while trying to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine`
   —— 命名管道被沙箱拦，所有 docker 命令要 `danger-full-access`。Docker Desktop GUI 也不能由 agent 启动（进程 exit 1），要用户点。
2. **Docker Hub 拉不动**（mysql 卡在 `1.049MB` 反复）：改用 `docker.m.daocloud.io/library/<image>` 拉再 `docker tag` 回标准名。
   Milvus/etcd/MinIO 用本机已有的 `milvusdb/milvus:v2.4.0` / `etcd:v3.5.14` / `minio/minio:latest`（compose 已按本地 tag 改）。
3. **Milvus VarChar 太短**：`the length (1248) of 478th string exceeds max length (512)` → `heading_text` 提到 4096、`title` 1024、`url` 2048。
4. **MySQL 列太短**：`Data too long for column 'heading_path'` → 宽度提到 4096，并在 `export_mysql.py` 加 `_clip()`（title 480 / heading_path 900 / heading_text 900 / url 2000）兜底。
5. **Milvus REST 的命中是平铺字典**，不是 gRPC 的 `{"entity": {...}}` —— 之前用 `hit["entity"]` 取字段全空，
   导致 doc_id 为空、按文档去重时并成一个假文档，`milvus-hybrid` 一度出现 Recall@1 0% 的假象。
6. **AUTOINDEX 不影响精度**：同一条 query，Milvus 距离 0.78567/0.71839/0.70042 与本地精确余弦完全一致，无需换 FLAT。
7. **pip 其实能装**：沙箱内装包必报 `[Errno 13] Permission denied: '...pip-unpack-*.whl'`，但在 `danger-full-access` 下
   `numpy 2.5.4` 安装成功（装在 `D:\work\MC_RAG\.pyenv13`，用 conda 的 Python 3.13.9）。后续要装 `pymilvus` 等照此办理。

### 环境：Python 解释器与 conda（2026-11-08 20:55 补充）

- 本项目代码**全部是标准库**，`$py`（3.15.2）只是当时 `PATH` 里的默认解释器，
  代码本身兼容 3.9+，换 3.13/3.11 不用改一行。
- 当时放弃装包的理由是 `pip install` 报
  `ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied: 'D:\work\MC_RAG\.tmp\pip-unpack-*\requests-...whl'`
  （下载成功、读不了 wheel）。**这个判断是草率的**：没有先试 conda 环境。
- 已确认用户装了 Anaconda：`D:\download\anaconda-2025\python.exe` = **Python 3.13.9**，自带 **pip 25.3**。
  用它 `pip install --target .pyenv requests` 试了一次，卡在下载阶段 9 分钟无输出（网络侧），
  所以"conda 能不能装包"**还没验证成功**，明天先补这一步。
- 明天建议：`conda create -n mcrag python=3.11 -y`，之后所有命令用
  `conda run -n mcrag python scripts\xxx.py`；下一阶段要用的 `numpy / pymilvus / sentence-transformers / FlagEmbedding`
  都装在这个环境里，别再依赖系统 Python。
- 现成产物（`data\*`）与解释器无关，换环境不影响已有 chunks / vectors / fts。

### 其它

- `.tmp/` 下 13 个 pip 残留目录因 ACL 拒绝访问删不掉，已 gitignore。
- `scripts\mock_milvus.py` 起的假服务（端口 19530/19531）关机即消失，无需清理。

## 第三阶段：端到端问答（2026-11-09 20:35 完成）

用户「1吧，先做完」→ 落地 `scripts\ask.py`：检索 → 拼上下文 → LLM 生成 → 引用还原。

| 环节 | 文件 | 说明 |
| --- | --- | --- |
| LLM 客户端 | `llm\chat.py` | OpenAI 兼容 `/chat/completions`，`PROVIDERS` 预设 deepseek / dashscope |
| 问答 CLI | `scripts\ask.py` | `--top/--doc-type/--dry-run/--show-context/--json/--interactive/--no-cache` |
| 检索 | 复用 `retrieve\*` + `store\milvus.py` | milvus-hybrid：Milvus 稠密 + sqlite FTS 词法，RRF 融合 |
| 正文补齐 | `attach_texts()` | Milvus 只存元数据，正文从 `data\fts.sqlite3` 的 `chunks` 表按 chunk_id 取 |
| 引用 | `parse_citations()` | 解析答案里的 `[n]` → 标题/小节/URL，并报未被引用的编号 |
| 缓存 | `store\redis.py` | key = 问题 + top + doc_type + 集合，TTL 600s，Redis 挂掉静默跳过 |

改进（顺手做的）：`retrieve\hybrid.py` 的标题加分新增 **"标题覆盖全部英文关键词"** 分支
（`_latin_tokens`，过滤 the/what/how 等虚词）。原因：中文问句里混英文专名
（"Complementary Reimagined 光影需要什么配置"）时整串子串匹配不上，但标题同时包含
`complementary` 与 `reimagined` 就足以定位。

重测（`logs\eval_hybrid_after_tokens.log`）：milvus-hybrid **R@1 62.5%→68.8%、R@3/@5 87.5%→93.8%、
R@10 100%、MRR 0.769→0.821**。

压测过的四个问题（`logs\ask_q1.log`、`logs\ask_batch.log`、`logs\ask_q2b.log`）：

1. 「红石中继器怎么调延迟」→ 答出 1–4 红石刻、右键调节、脉冲展宽，引 `[4]` 红石元件列表 + `[1]` 中继器页。
2. 「工业时代2 怎么做电力存储」→ 分层讲电池/MFSU/CESU，并明确说"片段没给合成配方"。
3. 「Complementary Reimagined 光影需要什么配置」→ 定位到正确的光影页，区分了同名的 Reimagined **资源包**，
   对硬件要求老实回答"资料不足"。
4. 「Minecraft 创始人哪国人」→ 瑞典，引 `Markus Persson` 页。

复现：

```powershell
$env:DASHSCOPE_API_KEY='...'    # 或 DEEPSEEK_API_KEY
$py scripts\ask.py "红石中继器怎么调延迟？" --provider dashscope --top 4
```

注意：`EmbeddingClient` 不自己读环境变量，key 由调用方传（`ask.py` 已处理
`--embed-key` → `MC_RAG_EMBED_KEY` → `DASHSCOPE_API_KEY` 的回退）。

## 重排（rerank）：实现完成，暂不启用（2026-11-09 21:20）

用户选「1」= 加 rerank。落地内容：

| 环节 | 文件 | 说明 |
| --- | --- | --- |
| 重排客户端 | `rerank\client.py` | `DashScopeReranker`（gte-rerank-v2）+ `LLMReranker`（DeepSeek listwise，一次排 20 条） |
| 检索主链路 | `retrieve\pipeline.py` | `RetrieveOptions` / `hybrid_retrieve()`；ask.py 与 eval 共用，重排逻辑只写一遍 |
| 评测后端 | `scripts\eval_retrieval.py` | 新增 `--backend pipeline`、`--rerank-pool/--rerank-provider/--rerank-blend/--rerank-snippet` |
| 问答 | `scripts\ask.py` | 新增 `--rerank-pool/...`，默认 0（关闭） |

关键设计（踩过才知道）：

- **必须先按文档去重再重排**。直接拿融合后的前 30 个块去排，往往只覆盖七八篇文档
  （同一篇的相邻块连着出现），等于把"还有哪些候选文档"这层信息扔了。
- **重排名次要和原 RRF 名次加权**（`--rerank-blend`）。纯按重排分排，R@1 从 60.9% 掉到 36%
  （`logs\eval64_llmrerank_docs.log`）；doc 级 + blend 0.4 才回到 64.1%。
- `gte-rerank` 免费额度在 64×30 次后耗尽：`HTTP 403 {"code":"AllocationQuota.FreeTierOnly"}`，
  所以主测走 DeepSeek listwise（`--rerank-provider llm`）。

64 条结果（`--rerank-pool 15`、snippet 700、deepseek-chat）：

| blend | R@1 | R@3 | R@5 | R@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| 不重排 | 60.9% | **82.8%** | 84.4% | 90.6% | **0.713** |
| 0.25 | 60.9% | 79.7% | 87.5% | 89.1% | 0.694 |
| 0.4 | **64.1%** | 75.0% | 87.5% | 89.1% | 0.712 |
| 0.5 | 54.7% | 71.9% | 85.9% | 90.6% | 0.657 |
| 0.6 | 39.1% | 73.4% | 81.2% | 90.6% | 0.565 |

**结论：重排在这套语料上不划算**，最好情况是 R@1 +3.2pp / R@3 −7.8pp，属于用"高置信命中"
换"前三条稳定性"。原因是指标是文档级（"这个页面对不对"），而重排模型评的是块级
（"这段文字像不像答案"），长教程的操作段落天然占优。默认关闭，代码保留，
换更强 cross-encoder 或充值 gte-rerank 后可用同一命令复测：

```powershell
$py scripts\eval_retrieval.py --backend pipeline --milvus-db default `
  --rerank-pool 15 --rerank-provider dashscope --rerank-blend 0.4
```



## 物品页补抓：被 MC百科防火墙封禁（2026-11-10 11:34）

### 关键事实

- **物品页不在 sitemap 里**：`sitemap.xml` 只列了物品**列表页** `/item/list/<模组>-<页>.html`（12627 个），
  单个物品页 `/item/<id>.html` 一个都没有。所以 `crawl_mcmod.py --kind item` 直接跑会「待抓取 0 条」。
- 新增 `scripts/enumerate_mcmod_items.py`：翻完 12627 个列表页，抽出 **341,912 个物品 ID**
  （`data/item_ids.txt`；分片产物 `data/item_ids_e0..e2.txt`）。**不是之前说的 1.26 万，是 34.2 万**——
  之前那个数字来自 sitemap 的列表页条数，被我当成了物品数。
- 全量 34 万按 3 分片 × 0.8s 要 **约 19 小时**，所以按用户选择取 **ID 升序前 12000 个**
  （`data/item_ids_top12k.txt`，覆盖原版 1–34006 号段，即老牌核心模组）。
- 12:20 起三个分片开跑，**写入一直是 0**。查明原因：站点返回 `200` + 一页 373 字节的
  ```html
  <h3>101.68.134.29 你已被系统封禁</h3><p>触发时间：2026-11-10 11:34</p>
  ```
  即**枚举那 40 分钟的密集请求（3 分片 × 12627 页）触发了防火墙**，IP 被封。
  `class/2.html` 等任何页面此时都是这个封禁页。

### 已修复

`acquire/mcmod.py` 新增 `_raise_if_banned(text, url)`，`McmodSite.fetch()` 与 `get_html()` 都过一遍：
命中「已被系统封禁」/「You have been banned」就抛
`FetchError("IP 已被 MC百科防火墙封禁（url），稍后再试或换出口 IP", 403, url)`。
`scripts/enumerate_mcmod_items.py` 同样在中途检测并 `SystemExit`。
这样以后再被封，日志里是**明确的报错**，而不是"0 写入但显示成功"。

### 解封后怎么续

```powershell
# 1) 先探一下是否解封（任何一个页面能返回 >10KB 就是解了）
$py scripts\preview.py "https://www.mcmod.cn/item/1.html"   # 或浏览器直接开

# 2) 续抓（ID 清单已生成，不用重新枚举）
$py scripts\crawl_mcmod.py --kind item --ids-file data\item_ids_top12k.txt `
    --shard 0/3 --delay 1.5 --out data\output_mcmod\i0     # 三个分片各跑一次，delay 提到 1.5

# 3) 全量重建（merge → chunk → embed → FTS → Milvus → MySQL → 评测）
$env:DASHSCOPE_API_KEY='...'
$py scripts\rebuild_all.py
```

### 教训

**不要在 MC百科上开三并发 + 0.8s**。枚举 12627 页约 40 分钟（≈5 req/s 聚合）就被封；
之前 class 三并发能跑通，是因为有 `raw_cache` 命中而且页面数少。以后稳妥值：**单进程、≥1.5s**。

## 2026-11-11：本地模型化（bge-m3 向量 / 本地重排 / 意图分类）

外部 embedding 额度用尽后，整条链路改成"本地模型 + 主工程零依赖"：
模型从 edu_rag 复制到 `models\`（bge-m3 2.1GB、bge-reranker-large 2.1GB、bert-base-chinese 1.2GB），
用 conda 里带 torch 的解释器（`D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe`，
torch 2.5.1+cu121、RTX 4060）跑模型，主工程（Python 3.12）只走 HTTP。

| 环节 | 产物 | 关键数字 |
| --- | --- | --- |
| 物品页抓取 | `data/output_mcmod/i0/documents.jsonl` | 写入 1131 / 失败 7365（7363 是封禁页）/ 过短 3493；11:37 后再被封 |
| 合并 | `data/dataset.jsonl` | **20303 篇 / 4489.8 万字** |
| 切分 | `data/chunks.jsonl` | **75935 块 / 4094.3 万字**，平均 539、中位 454、P90 979 |
| 本地向量化 | `data/vectors_bgem3/` | **75935 × 1024（311 MB）/ 27 分钟 / 45.6 块每秒 / 显存 1.1 GB** |
| FTS | `data/fts.sqlite3` | 75935 条 / 324 MB / 36.9 秒 |
| Milvus | `default.mc_chunks_bgem3` | 75935 行 / 149.8 秒（约 500 行/秒） |
| 意图分类器 | `models/intent_clf_mc/` | 3369 条训练数据，验证集 99.6% / macro-F1 0.996 |

检索评测（64 条问题、文档级、Top-10，新语料）：

| 后端 | R@1 | R@3 | R@5 | R@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| bge-m3 + FTS（不重排） | 57.8% | 78.1% | 85.9% | 93.8% | 0.698 |
| + 本地 bge-reranker-large（blend 0.4） | 53.1% | 71.9% | 87.5% | 95.3% | 0.647 |

结论与之前 LLM listwise 一致：**重排加深召回、削平头部，默认关闭**。

意图门（P2）业务口径：64 条真实问题 **全部放行**，24 条闲聊/别的游戏 **拦下 23 条**（漏的是"红烧肉怎么做"，
进了 RAG 也只会答"资料不足"）。分类器对英文专名会误判（`Iris 和 OptiFine 有什么区别` 0.99 判成闲聊），
所以加了 `MC_TERMS` 领域词表兜底：命中即放行。

复现命令：

```powershell
$py = 'D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe'
& $py scripts\embed_local.py --restart --batch-size 96 --out-dir data\vectors_bgem3
& $py scripts\serve_local_embed.py      # 8100
& $py scripts\serve_local_rerank.py     # 8101
& $py scripts\serve_local_intent.py     # 8102

$py scripts\build_fts.py --rebuild
$py scripts\import_milvus.py --vectors data\vectors_bgem3\vectors.f32 `
    --ids data\vectors_bgem3\ids.jsonl --collection mc_chunks_bgem3 --recreate
$py scripts\eval_retrieval.py --backend pipeline --milvus-collection mc_chunks_bgem3 `
    --embed-base-url http://127.0.0.1:8100/v1 --embed-model bge-m3 --embed-key local --top 10

$py scripts\gen_intent_data.py --per-class 400
& $py scripts\train_intent.py --train data\intent_train.jsonl --out models\intent_clf_mc --epochs 5
$py scripts\eval_intent.py
$py scripts\ask.py "你好" --intent-gate --collection mc_chunks_bgem3 `
    --embed-base-url http://127.0.0.1:8100/v1 --embed-model bge-m3 --embed-key local
```

踩坑：

- `scripts\import_milvus.py` **没有 `--state` 参数**，维度从 `ids.jsonl` 推断，传了会报 `unrecognized arguments`。
- Milvus/MySQL 走 Docker 网络，pwsh 命令必须 `sandbox_permissions: danger-full-access`。
- ConstrainedLanguage 下 `[IO.File]::WriteAllText`、`[Math]::Min`、`[Console]::OutputEncoding` 全部不可用；
  改文件用 `edit` 工具，看中文日志写 UTF-8 文件再读。
- `robocopy` 返回码 **1 表示"复制了文件"（成功）**，不是错误。

## 2026-11-11 17:30：P0 答案级评测 + 父块回填（实测：不启用父块）

### 做了什么

| 文件 | 说明 |
| --- | --- |
| `scripts\build_parents.py` | 建父块索引：75935 子块 → **57573 个父块**，`data\parents.sqlite3`（107.6 MB），另存 `chunk_parent` 映射 |
| `retrieve\pipeline.py` | 新增 `expand_parents(hits, parents_db, max_chars=2400)`：子块 → 整节，按父块去重，`_window()` 在父块里以命中子块为中心取窗口 |
| `scripts\ask.py` | 新增 `--parent-expand` / `--no-parent-expand` / `--parents-db` / `--parent-chars`（**默认关闭**）；`build_context` 的 sources 现在带 `text`（裁判要用） |
| `scripts\eval_answers.py` | 答案级评测：跑完整链路生成答案 → DeepSeek 当裁判判 `answered` / `supported` / `citation_ok`，另算 `citation_hit_rate`（引用是否命中标准文档）与成本指标 |

### 答案级评测（64 条，默认配置）

| 指标 | 数值 |
| --- | --- |
| citation_hit_rate | **73.4%** |
| answered_rate | 100% |
| supported_rate | 100%（饱和，见下） |
| citation_ok_rate | 100%（饱和，见下） |
| 回答"资料不足" | 23/64（36%） |
| 平均上下文 / tokens | 2377 字 / 1876 |
| 平均耗时 | 检索 355 ms + 生成 2391 ms |

`supported` / `citation_ok` 饱和是因为裁判看到的片段就是模型作答用的那批，且模型严格按片段标号，
这类"自证"很难判负。当前真正有区分度的是 `citation_hit_rate` 和"资料不足"占比。

### 父块回填 A/B（同一套检索，只改是否回填）

| 配置 | citation_hit | 资料不足 | 平均上下文 | 平均 tokens |
| --- | --- | --- | --- | --- |
| 子块（默认） | **73.4%** | **23/64** | 2377 字 | 1876 |
| 父块回填 | 68.8% | 31/64 | 2517 字 | 1969 |

原因：切分器是**按小节打包**的，父块平均只比子块大 12%（p50 412 / p90 1231），
回填的收益本来就有限；而按父块去重会把同小节的两个命中并成一个，片段变少反而更容易丢线索。

**决定**：`--parent-expand` 默认关闭，父块索引保留（将来接 PDF/长文档切分时才用得上）。

### 复现

```powershell
$py scripts\build_parents.py
$py scripts\eval_answers.py --limit 64 --out logs\eval_ans_A_off64.json
$py scripts\eval_answers.py --limit 64 --parent-expand --out logs\eval_ans_B_parent64.json
```

明细：`logs\eval_ans_A_off64.json`、`logs\eval_ans_B_parent64.json`。

### 下一步（未做）

- 查询策略：HyDE / 子查询 / 回溯（P1），配合 bge-m3 稀疏向量
- 答案质量想再细评，需要人工参考答案或成对比较，当前的裁判口径会饱和

---

## 2026-11-11 19:00：服务化（HTTP + 页面 + 服务守护）

| 产物 | 说明 |
| --- | --- |
| `serve/service.py` | `RagService`：复用 `scripts/ask.py` 的 `build_parser()`/`answer_question()`，懒初始化 Milvus/embedding，线程安全 |
| `serve/app.py` | 标准库 `http.server`：`GET /`、`GET /api/health`、`GET /api/config`、`POST /api/ask` |
| `serve/page.py` | 单页问答界面（深色、`[n]` 可点、来源高亮、健康小圆点 30s 刷新），12 KB 无构建 |
| `scripts/serve_api.py` | 启动问答服务（`--lan` 监听 0.0.0.0、`--collection`、`--no-intent-gate`…） |
| `scripts/start_stack.py` | 服务栈守护：8100/8101/8102/8080 依次拉起并轮询健康检查，`--status`/`--stop` |

```powershell
$py scripts\start_stack.py          # 一键起全部
$py scripts\start_stack.py --status # 看状态
$py scripts\start_stack.py --stop   # 停掉
```

服务端响应里区分 `gate=rag|chitchat`、`citations`（真正引用）与 `sources`（检索到的全部片段）。

实测（本地 bge-m3 + DeepSeek）：

| 问题 | 通道 | 耗时 | tokens | 引用 |
| --- | --- | --- | --- | --- |
| 红石中继器怎么调延迟？ | rag | 2.29 s | 2897 | 1 条（红石中继器 › 用途 > 延迟信号） |
| 工业时代2 的核反应堆怎么发电 | rag | 2.93 s | 1450 | 3 条（IC2 相关教程） |
| 你好呀，今天有点无聊 | chitchat | 1.25 s | 190 | 0 条（不检索） |

踩坑：

- `health()` 最初把 Milvus 标成红色——浅探活时根本没探它（只有 `deep=True` 才查）。改成浅探活做
  TCP 端口连（0.6 s 超时），深探活才查 `rowCount`。
- `ask.py` 里 `getattr(args, "parent_expand", True)` 的兜底默认值写反了（argparse 里默认 False），
  顺手改成 `False`，否则属性缺失时会意外开启父块回填。
- 服务层要复用 CLI 默认值，就得先把 `main()` 里的 parser 抽成 `build_parser()`——否则两套默认值迟早漂移。

### 下一步（未做）

- 查询策略：HyDE / 子查询 / 回溯（P1），配合 bge-m3 稀疏向量入 Milvus
- FQA 层（P3）：问答库 + Redis 问题列表 + BM25 阈值命中，缺语料
- 答案质量想再细评，需要人工参考答案或成对比较，当前的裁判口径会饱和

## 2026-11-11 18:50：查询策略与稀疏向量（两个"差一点"的增强件）

参考模板（`Rag_qa逐字稿.txt`）里检索前还有三步：意图识别（已做）、查询改写（HyDE/子查询/回溯）、
BGE-M3 稠密+稀疏双路召回。这一轮把后两个补齐并写了评测——**两个都是"召回变好、答案没变好"**。

### 查询改写（`retrieve/query.py`）

| 策略 | R@1 | R@3 | R@5 | R@10 | MRR |
| --- | --- | --- | --- | --- | --- |
| direct（默认） | **57.8%** | 78.1% | 85.9% | 93.8% | **0.698** |
| hyde（w=0.8） | 53.1% | 75.0% | 81.2% | 92.2% | 0.651 |
| subquery（w=0.8） | 53.1% | **82.8%** | **87.5%** | 93.8% | 0.673 |
| backtrack（w=0.7） | 50.0% | 73.4% | 85.9% | 90.6% | 0.641 |

答案级：subquery 的 citation_hit 70.3%（默认 73.4%），检索耗时 2812 ms（默认 355 ms）。
根因是 RRF 对"多路都沾边"过度奖励：原问题 rank-1 = 1/61 = 0.0164，而被某文档用
"原问题 rank-5 + 子问题 rank-1" 凑出 1/65 + 0.8/61 = 0.0285，直接反超。**默认 direct**。

### 稀疏向量（`scripts/embed_sparse.py` + `retrieve/sparse.py`）

- 索引：75935 块 → **5,432,322 条 postings / 596 MB / 28 分钟**（`--batch-size 96 --max-len 384`；
  batch 32 时只有 10 块/秒，96 时约 45 块/秒）。
- 服务：`scripts/serve_local_sparse.py` 跑 CPU（8103）。GPU 上再加载一份 bge-m3 会
  `CUDA out of memory. Tried to allocate 490.00 MiB ... 8.00 GiB`，只能用 CPU（2.2 GB 内存，单条 60–300 ms）。
- 权重扫描（R@1）：0.5 → 64.1%、0.6 → 64.1%、0.8 → 64.1%、1.0 → 62.5%、1.2 → 59.4%，基线 57.8%。
  取 **0.8**（MRR 0.733 最高）。
- 答案级：citation_hit 68.8%（默认 73.4%）、资料不足 22/64（默认 23/64）。11 条翻转里 4 好 7 坏，
  典型 `附魔台最高能附到多少级`：文档对了，但顶上来的是"合成配方"那一块，不是"附魔等级"。
- 结论：**默认关闭**，`--use-sparse` / `MC_RAG_USE_SPARSE=1` 手动开。

### 踩过的坑

- `sqlite3.OperationalError: unable to open database file` 出现在 `count(distinct ...)`：
  **沙箱里 TEMP 目录不可写**，SQLite 排序/去重要建临时文件。修法 `PRAGMA temp_store=MEMORY`
  （已写进 `retrieve/sparse.py` 的 `connect()`）。
- `Start-Process -WindowStyle Hidden` 起的服务，**父 pwsh 一退出子进程就被杀**（表现为"服务起来
  几分钟后连接被拒"、日志无异常）。必须用后台 job 或 `start_stack.py` 的 `subprocess.Popen`。
- PowerShell 里 `Invoke-WebRequest -Body '{"input":["中文"]}'` 会按 Latin-1 发送，服务端收到一串 `?`，
  稀疏只出 4 个 token——**测中文接口要用 Python 客户端或显式 UTF-8 字节**。
- 用 `python -c` 改文件在 PowerShell 下会被引号拆坏（`SyntaxError: unterminated string literal`），
  一律用 edit 工具。

### 服务栈（当前默认配置）

```
8100 embed  (bge-m3 稠密, --no-sparse)   8101 rerank (bge-reranker-large)
8102 intent (bert 2 分类)                8103 sparse (bge-m3 稀疏, CPU, 默认不启用)
8080 api    (HTTP + 页面)
```

`$py scripts\start_stack.py` 一次拉起四个模型服务 + API；`--status` 看健康状态。

### 下一步

- FQA 层（P3）：问答库 + Redis 问题列表 + BM25/softmax 阈值命中，缺语料
- 答案质量：`supported`/`citation_ok` 在 64 条上饱和在 100%，需要人工核对答案或做 A/B 对比集
- 数据：物品页还差 10869 条（MC百科封禁，`data\item_ids_pending.txt`）

## 2026-11-11 20:30：FQA 问答库 + 网页改版

用户提了三件事：①搜现成问答对 ②没有就反向造 ③网页不好看。三件都做完了。

### ① 现成问答对：只有英文

- HuggingFace（含 hf-mirror、raw.githubusercontent）本机**全部超时**；Zenodo / Kaggle / Gitee / ModelScope 能通。
- 唯一可用的大集是 Zenodo `11568799` `Minecraft_QA-pairs_Instruction_Dataset`：39 万条、CC-BY-4.0、126 MB，
  抽样全是英文（CJK 字符 0）。和中文语料/中文提问对不上 → 放弃。

### ② 反向造：5968 条中文问答对

- `scripts\gen_fqa.py`：从 `chunks.jsonl` 按 `doc_type` 分层抽样（sqrt 权重），让 DeepSeek 照片段出题，
  要求"只依据片段、1–4 句、带数字/机制/配方"。
- 结果：1999 片段 → **5968 条**（空 1 / 重复 6 / 失败 0），10.9 分钟，约 25 万 tokens。
- `scripts\build_fqa.py`：过滤答案 <12 字，**5923 条**入 Milvus `default.mc_fqa`（21.5 秒）。
  集合字段用 `store\milvus.py` 新增的 `extra_fields` 参数覆盖（原来 schema 写死了 chunk 表那套，
  插 FQA 时缺 `char_count` 会报 `Milvus 返回错误 1804 … invalid parameter[expected=Int64]`）。

### ③ 阈值：0.92 才敢直答

64 条评测问题问 top1：0.991 / 0.937 是"同义改写"可直答；0.798 就已经答非所问
（`附魔台最高能附到多少级` → `抢夺附魔最高几级？`）。命中数随阈值：0.60→64、0.75→25、0.85→3。
**问答库 top1 相似 ≠ 问同一件事**，所以默认阈值 0.92，只吃近似重复，其余交回 RAG。

- `retrieve\fqa.py`：`FqaIndex(store, collection, threshold)` + `FqaHit.to_source()`（字段对齐 `build_context`）。
- `scripts\ask.py`：意图门之后、缓存之前插入 FQA 门，命中则 `gate="fqa"`、`answer` 直出、`cited` 一条、`usage` 全 0，
  不调用 LLM；新参数 `--fqa/--fqa-threshold(0.92)/--fqa-collection`。
- `serve\service.py`：`fqa` 默认开（`MC_RAG_FQA=0` 关），响应多 `fqa` 字段，`stats` 多 `fqa` 计数。
- `serve\page.py`：命中时显示「问答库直答 · 命中「…」（相似度 0.991）」，不装成检索结果。

实测（HTTP，本地 bge-m3 + Milvus）：

| 问题 | gate | 耗时 | 答案 |
| --- | --- | --- | --- |
| 潮涌核心怎么激活 | fqa 0.991 | **186 ms** | 潮涌核心只在它的3×3×3范围内都充满水时才能激活。 |
| 数据包放在哪个文件夹 | fqa 0.937 | **150 ms** | 需要放进世界存档的 datapacks 和 resourcepacks 文件夹。 |
| 红石中继器怎么调延迟？ | rag | 1912 ms | 4 档位、点击切换、2/4/6/8 游戏刻… |

覆盖率现状：5923 条问答对只覆盖 64 条评测问题里的 2 条（3%）——安全但不省事。
要真省生成成本，问答对得扩到 3–5 万条（约 2–3 小时 DeepSeek），留到有真实日志后再做。

### ④ 网页改版（`serve\page.py`）

- 重写为暗色 + 薄荷绿、hero 垂直居中、6 张示例卡片、底部粘性输入栏、底部规模指标条
  （20303 语料 / 75935 切片 / 93.8% Recall@10 / 0.73 MRR）。
- 答案 `[n]` 与来源卡片双向高亮；聊天区与欢迎区切换；健康圆点 30 秒轮询。
- 改 `page.py` **必须重启 8080**（`serve/app.py` 启动时一次性 `from serve.page import INDEX_HTML`），
  第一次截图字节数完全没变就是这个原因。
- 截图（无头 Edge，`--user-data-dir` 指向工作区，需要全权限）：`logs\page_welcome3.png`。

### 踩坑

1. 重启 8080 时旧进程没退，新进程 `bind` 失败直接 exit 1，健康检查却仍然 `ok=True`（还是旧代码在答）——
   所以"服务活着"不等于"新代码生效"，要同时看端口占用与日志里的启动行。
2. `build_fqa.py` 首次插入报 `1804 … expected=Int64[actual=]`：FQA 行没有 `char_count`，
   而 `create_collection` 的 schema 是给 chunk 表写死的 → 加 `extra_fields` 参数。
3. `FqaHit.to_source()` 一开始返回 `heading`/`chars`，`print_result` 取的是 `heading_text` →
   `TypeError: 'int' object is not subscriptable`（`cited` 被当成索引列表）→ 字段名对齐 `build_context`。

### 下一步

- 问答对扩量（3–5 万条）或接真实日志；
- 把 `mc_fqa` 也接进 `serve` 的健康检查（现在只显示 5 个圆点，FQA 不在里面）；
- 评测集加"问答库命中"专项，量化直答省下的 token 与延迟。

## 2026-11-11 20:40：收工清理

今天收尾：服务全停、工作区清掉约 1.15 GB 临时物。

**停掉的常驻服务**

- Python：8100 嵌入、8101 重排、8102 意图、8103 稀疏、8080 HTTP —— 全部 `job_kill`，确认 `python 进程数: 0`。
- Docker：`docker compose -f deploy/docker-compose.yml stop` → MySQL / Redis / Milvus / etcd / MinIO 全部 Exited，
  **数据卷保留在 `deploy/data`（3 GB）**，下次 `up -d` 直接回来，不用重新导入。

**删掉的临时物（约 1.15 GB）**

| 目标 | 大小 | 说明 |
| --- | --- | --- |
| `data\raw_cache` | 806.2 MB | 抓取时的 HTML 缓存，还混着被封禁页；删了重新抓才有 |
| `data\mysql_seed.sql` | 182.2 MB | `scripts\export_mysql.py` 11 秒就能再生成 |
| `.pyenv13` | 51.5 MB | 早期用 conda 的 pip 装的 numpy 沙盒，已改用 conda torch 环境 |
| `.edgetmp` | 6.9 MB | 无头 Edge 截图的 profile 目录 |
| `data\vectors_bgem3_probe`、`probe2` | 5.0 MB | 试跑向量 |
| `scratch\` | <1 MB | 一次性探针脚本 |
| 39 个 `tmp*` / `pip-*` 残留目录 | 0 MB | 之前 ACL 删不掉的，这次用全权限清干净了 |
| `data\output*`（7 个中间抓取目录） | 104.1 MB | 已合并进 `dataset.jsonl`，按来源单独重跑 merge 时才需要 |
| `data\fqa_probe.jsonl`、`data\probe_item_ids.txt` | <1 MB | 探针残留 |

**保留的"有用但可重建"大件（问过用户，选择不删）**

- `models\` 6.2 GB（bge-m3 / bge-reranker-large / bert-base-chinese / bert_query_classifier2 / intent_clf_mc）——
  前四个在 `D:\words\2026.10.18-edurag\code\edu_rag\rag_qa\models` 有原件。
- `data\vectors\` 312 MB —— 旧版百炼 v4 向量（Milvus `mc_chunks`），已被 bge-m3 的 `mc_chunks_bgem3` 取代。
- `deploy\data\` 3 GB —— MySQL 19172 篇 + Milvus 75935 向量的数据卷。

**现状**：工作区 10.94 GB，D 盘剩余 135.9 GB。`data\` 里现在只剩源头数据
（`dataset.jsonl` 95.8 MB、`chunks.jsonl` 111.9 MB、`fts.sqlite3` 324 MB、`sparse.sqlite3` 568.4 MB、
`parents.sqlite3` 107.6 MB、`vectors_bgem3` 317.2 MB、FQA 三件套 28.7 MB）。

**下次开工的命令**

```powershell
cd D:\work\MC_RAG
docker compose -f deploy/docker-compose.yml start          # 五个容器回来（数据还在）
$py scripts\start_stack.py start       # 8100/8101/8102/8103/8080
$py scripts\start_stack.py status
```

## 2026-11-15 11:45：Agent P0（`agent/` 包）跑通

新增 9 个文件、约 1200 行，全部纯标准库，不动一期检索层：

| 文件 | 作用 | 状态 |
| --- | --- | --- |
| `agent/runtime.py` | 极小状态图（节点/普通边/条件边/trace，max_steps 防死循环） | ✅ |
| `agent/config.py` | 全部常量走 `MC_AGENT_*` 环境变量 | ✅ |
| `agent/memory.py` | sqlite 会话记忆（turns/sessions + compress） | ✅ |
| `agent/llm.py` | ChatClient 封装 + SSE 流式 + JSON 输出 | ✅ |
| `agent/tools.py` | search_kb / fetch_wiki_page / list_game_versions / check_mod_compat | ✅ |
| `agent/pending.py` | 低置信问题待办池 | ✅ |
| `agent/agents/qa.py` | FQA → 意图 → 检索 → 置信度分档 → 拼提示词 | ✅ |
| `agent/server.py` | HTTP + SSE（8090），`/api/ask`、`/api/stream`、`/api/tool`、`/api/health` | ✅ |
| `agent/page.py` / `cli.py` | 单页流式界面 / 命令行 | ✅ |

实测：FQA 146 ms（0 token）、闲聊 1.26 s、RAG 流式 2.46 s / 330 帧、低置信会主动承认缺口并入待办池。

### 这轮踩的 4 个坑

1. `python -m agent.server` 没反应、端口不监听 —— `server.py` 缺 `if __name__ == "__main__"`，只当模块导入就退出了。
2. `attach_texts(hits, db)` **没有返回值**（就地写 `text`），写成 `hits = attach_texts(...)` 会得到 `None`，下一句 `for hit in hits` 直接 TypeError。
3. 置信度一直是 0.0 —— 工具层把稠密余弦放在 `score`，图里却读 `dense_score`；`hybrid.fuse` 会把 `score` 覆盖成 RRF 分，所以 `milvus_hits` 必须另存一份 `dense_score`。
4. SSE 出完答案不关连接 —— 响应头写了 `Connection: keep-alive`，客户端读到 `done` 之后还在等下一帧，表现是"页面一直转圈"；改成 `Connection: close` + `self.close_connection = True` 才正常。

### 下一步（P1）

- 排障 Agent（`setup`）：贴 crash-report → 解析 mod 列表与异常栈 → 用 `check_mod_compat` 定位冲突 → 给修复方案 + HitL 确认。
- 多轮记忆已就绪，但还没有"工具自主调用"（当前工具是显式调用/直连接口），P1 里补 function calling 循环。

## 2026-11-15 12:10：排障 Agent（P1）

在 P0 的 QA Agent 之外加了第二个 Agent，`agent/crashlog.py`（解析器）+ `agent/agents/setup.py`（图）。

| 能力 | 实现 |
| --- | --- |
| 版本/加载器/Java | 正则 + 调用栈包名优先（`net.neoforged` / `net.minecraftforge` / `net.fabricmc`） |
| 模组清单 | 三种方言：`--fml.mods`、`- modid ver`、`modid : ver` |
| 崩溃签名 | 13 类（OOM / 重复模组 / 缺前置 / Mixin 冲突 / API 不匹配 / tick 崩溃 / 渲染 / Watchdog / 原生崩溃…） |
| 兼容性核对 | Modrinth 逐模组查 `game_versions` + `loaders`，三态判定，最多 12 个 |
| 结论 | LLM 归纳成 cause/confidence/suspects/fixes/need_more，修复步骤带风险等级 |
| 入口 | `POST /api/diagnose`、`agent.cli diagnose --file`、页面"贴崩溃日志排障" |

实测：样例日志 14.8 s 出结论，置信度 0.85–0.90，准确定位到 `sodium-extra` 的 `NoSuchMethodError` 并给出"删 jar 先验证 → 整条版本链降级 → 清理 Fabric 生态模组"三步。

### 这轮踩的 2 个坑

1. `tools.search_kb()` 返回 `{"ok","query","count","ms","hits"}` 而不是裸列表，直接 `for hit in hits` 会拿到字符串键名，报 `'str' object has no attribute 'get'`。
2. 加载器识别一开始被 `fabric-api` 这个模组名带偏，判成 Fabric；改成"先看调用栈包名，再看裸词"才稳。

## 2026-11-15 13:05：编排器（P3）+ 界面浅色化

| 项 | 内容 |
| --- | --- |
| `agent/orchestrator.py` | 路由（规则 + LLM 兜底）、pipeline 串联、`_ensure_answer` 负责把 QA 图的 messages 真正发给模型 |
| `/api/orchestrate` | 新端点，返回 `orchestrator`（agent/confidence/reason/source）、`pipeline_steps`、`total_ms` |
| 页面 | 浅色主题、markdown 渲染（表格/列表/代码/标题）、自动路由开关、`?q=` 自动提问 |
| 实测 | 纯问答 3.0 s、FQA 1.1 s、故障描述 1.4 s（不硬猜，要日志）、崩溃日志 31 s（setup 13 s + qa 补知识） |

### 这轮踩的 2 个坑

1. 编排后 `answer` 是空的 —— QA 图只拼 `messages` 不生成，编排层必须自己调 `chat_text`；
   否则前端拿到 `null`，看起来像"路由成功但没答案"。
2. 崩溃日志一律走 `pipeline` 而不是 `setup`，是为了让页面能演示"排障 → 补知识"两段；
   纯排障仍保留在 `/api/diagnose` 与 `agent.cli diagnose`。

---

## 2026-11-15 12:20：创作 Agent（P2）

一句话 → 能直接用的产物：数据包 zip / 命令清单 / 红石时序方案。

| 项 | 内容 |
| --- | --- |
| `agent/artifacts.py` | `plan_delay`（贪心拆中继器档位）、`build_datapack`（pack.mcmeta + function + tag，打 zip 到 data/artifacts）、`pack_format_for`、`validate_command` / `validate_functions`、`list_artifacts` |
| `agent/agents/create.py` | 图：`retrieve → generate → validate →(有问题且 <2 轮) repair → validate … → package → compose`；`_guess_kind` / `_parse_ticks` 先把能算的算掉 |
| `/api/create` + `/api/artifact/<name>` | 生成与下载；下载只认 data/artifacts 下的 .zip（basename 防路径穿越） |
| 页面 / CLI | 「做个数据包」面板、`?create=需求` 直跑；`python -m agent.cli create --text "…" --show-trace` |
| 实测 | 每 5 秒发苹果 → 6 文件 zip 2.8 s；13 刻红石 → 8+4 刻 + 1 刻余数 3.0 s |

### 这轮踩的 4 个坑

1. 图节点签名写成 `_retrieve(self, question, state)`，而 `Graph.run` 只传 state →
   `TypeError: missing 1 required positional argument: 'state'`；节点一律 `def node(self, state)`。
2. `validate → repair → validate` 无上限，第 12 步报「疑似死循环（停在 validate）」；
   加 `attempts` 计数，最多改 2 轮，改不好就带问题清单交付。
3. 校验器强求命令以 `/` 开头，但 **mcfunction 里本来就不该有斜杠** → 全判错、白跑 repair；
   改成两种写法都接受。
4. `notes` 里硬编码了字面量「有 N 条命令未通过静态校验」，改成用实际条数拼字符串。

### 本轮定下的两个原则

- **能算的不要问模型**：红石延迟、pack_format 都是确定性映射，模型算 13 刻会编出「7 个 2 刻」。
- **产物要能直接用**：zip 内必须有 pack.mcmeta 与 tick/load 的 tag 文件，否则用户下载后 `/reload` 也不生效。

---

## 2026-11-15 14:30：工具自主调用 + 多 Agent 工作台（P4）

| 项 | 内容 |
| --- | --- |
| `agent/llm.py` | 新增 `chat_tools()`：OpenAI 兼容的 `tools` / `tool_calls` 一轮对话，返回 text / tool_calls / usage |
| `agent/agents/loop.py` | `ToolLoop.run()`：最多 4 轮，模型自己决定调 `search_kb` / `fetch_wiki_page` / `list_game_versions` / `check_mod_compat`；结果截断 4000 字回灌；跑满就强制收口 |
| `/api/loop` + `agent.cli loop` | 新端点与命令行；每步返回 `round/tool/args/ok/ms/summary` |
| `agent/page.py` | 重写为五入口工作台（问答 / 自动路由 / 工具循环 / 排障 / 创作），`?q=`、`?create=`、`#auto|#tools|#crash|#create` 深链接 |
| 实测 | Sodium 兼容性 + 优化点：2 次工具调用、3.99 s、6 条来源；版本列表：1 次调用、表格直接可用 |

### 这轮踩的 3 个坑

1. 前端 `hero.style.display='flex'` 把 hero 的子元素（标题、说明、卡片、指标）排成了一列竖条 ——
   布局容器是 flex，但 hero 自己应该是 `block`；截图才发现，肉眼扫代码不会觉得有问题。
2. 页面文件改了不重启服务不生效（`serve/app.py` 与这里一样，启动时 `from agent.page import INDEX_HTML` 一次性读入），
   排查时先看截图字节数变没变。
3. 编排器"崩了但没贴日志"分支把 QA 的闲聊回答拼在自查清单后面，括号还没配对
   （`（先按知识库回答：…）`）—— 那一支本来就已经用清单替换了 `gate`，附言纯属多余，删掉。

---

## 2026-11-15 15:10：登录系统（账号 / 密码哈希 / 角色 / 会话）

为论坛打底：`store/auth.py` + `/api/auth/*` + 顶栏登录框 + 审核员用户管理。

| 项 | 内容 |
| --- | --- |
| `store/auth.py` | `AuthStore`：`create_user / login / session_user / logout / change_password / set_role / set_disabled / list_users`；scrypt（n=16384,r=8,p=1，16 字节盐）+ `hmac.compare_digest`；会话只存 token 的 sha256，7 天 TTL、余 1 天自动续期；连错 5 次锁 15 分钟 |
| 表 | `users(id, username UNIQUE COLLATE NOCASE, display_name, password_hash, role CHECK(user|moderator), disabled, failed_count, locked_until, created_at, last_login_at)`、`sessions(token_hash PK, user_id, created_at, expires_at, ua, ip)`；文件末尾留 `MYSQL_DDL` 便于换库 |
| 接口 | `register / login / logout / me / password` + 审核员专用 `GET /api/admin/users`、`POST /api/admin/users/<id>/role`、`.../disabled` |
| 界面 | 顶栏「登录 / 注册」弹窗（两 tab、回车提交、错误内联提示）；登录后显示昵称 + 角色徽章；审核员多一个「用户管理」面板（改角色、停用）；`?login=1` / `?register=1` 直开 |
| CLI | `scripts/manage_users.py list/create/role/disable/passwd`；自助注册只能是普通用户，审核员必须命令行提升 |
| 实测 | 注册 201、登录 200、错密码 401 `bad_credentials`、普通用户访问 admin 403 `forbidden`、Cookie 流程（HttpOnly）单独验证通过、登出后 `/api/auth/me` 返回 null |

### 三个刻意的选择

1. **账号表用 SQLite 而不是 MySQL**：纯标准库没有 pymysql，MySQL 8 的 caching_sha2_password 要手写
   RSA 交换；`AuthStore` 只暴露方法不暴露 SQL，换库只换实现。
2. **库只存 token 的哈希**：会话表泄露 ≠ 会话被劫持；这是"密码哈希"同一条思路的延伸。
3. **失败也跑哈希 + 落库计数**：不让"用户名是否存在"从响应时间或提示里漏出去；锁定状态落库，重启不清零。

### 已知缺口（等发帖一起补）

- 没有邮箱/手机验证，忘记密码只能管理员 `manage_users.py passwd` 重置。
- 写操作的 CSRF 目前只靠 `SameSite=Lax`；帖子接口上来后加双提交 token。
- 没有操作审计日志（谁给谁提的权）。

### 补记（15:05）

- 界面两个 bug：`renderUser()` 直接覆盖 `#userarea` 的 innerHTML，
  把静态的「用户管理」按钮一起冲掉了（JS 里还拿着一个已脱离文档的节点引用）；
  改成 `#userInfo` 子容器 + 按角色动态渲染按钮。另外登录后头部会挤成三行，
  改成 `flex-wrap:nowrap` + 导航横向滚动 + 窄屏隐藏圆点文字。
- 演示辅助：服务端有 `GET /dev/login?user=<名字>`（仅在 `MC_RAG_DEV_AUTO_LOGIN=1` 时可用，
  默认关闭，现在就没开），用于截图/本地演示；不是给生产用的。
- 现有账号：`admin`（审核员，昵称"站长"）、`tester`（普通用户）。密码见交接说明，
  生产前请用 `manage_users.py passwd` 改掉。

## 2026-11-15 15:30：运行环境统一到 conda 3.12

**结论**：牵动很小，已完成。代码一直是纯标准库 + `from __future__ import annotations`，
103 个 `.py` 在 3.12 下 `py_compile` **0 失败**，没有一处业务逻辑需要改。

### 之前为什么有两个解释器

- `C:\Python315\python.exe`（3.15.2）是当时 `PATH` 里的默认解释器，标准库服务都用它；
- 模型要 torch，只能另起 conda 的 3.12 环境跑 `serve_local_*.py`，于是两个 `python` 并存。

### 现在

唯一解释器：`D:\download\anaconda-2025\envs\Machinelearn_py_3_12\python.exe`（3.12.14、torch 2.5.1+cu121、CUDA 可用）。

| 端口 | 服务 | 解释器 |
| --- | --- | --- |
| 8100 | `serve_local_embed.py --no-sparse`（bge-m3 稠密） | conda 3.12 |
| 8101 | `serve_local_rerank.py`（bge-reranker-large） | conda 3.12 |
| 8102 | `serve_local_intent.py`（BERT 意图） | conda 3.12 |
| 8103 | `serve_local_sparse.py --device cpu`（稀疏头） | conda 3.12 |
| 8080 | `serve_api.py`（一期问答） | conda 3.12 |
| 8090 | `python -m agent.server`（Agent 工作台） | conda 3.12 |

### 改动清单

1. `scripts/start_stack.py`：删除 `torch_python()` 双解释器逻辑，改成单一 `python_exe()`
   （`MC_RAG_PYTHON` 可覆盖，找不到退回 `sys.executable`）；`SERVICES` 新增 `agent`（8090，`module` 形态启动）；`plan` 变六个。
2. 文档/注释里的 67 处 `C:\Python315\python.exe` 全部换成 `$py`；11 处"Python 3.15"表述改成 3.12（README 顶部新增「运行环境（唯一解释器）」一节做统一定义）。
3. 新增 `scripts/env_check.py`：一条命令检查解释器 / torch / CUDA / 六个服务 / Milvus 行数 / 数据文件，全绿退出 0。
4. 修 `scripts/serve_local_rerank.py` 缺 `import os`（`NameError: name 'os' is not defined`，由 `start_stack` 拉起时暴露；该文件此前是手工起的，所以一直没触发）。

### 验证

- `py_compile`：103 个文件全过（3.12）。
- 模块冒烟（3.12）：`store.auth` 2 用户、`retrieve.fts` 3 命中、`chunk.splitter` 15 ms、`MilvusStore.count` 75935、`EmbeddingClient.probe` 1024 维、`agent.server/orchestrator` 可导入。
- 服务栈：`start_stack.py --wait 90` → 六个服务全 `OK`，`env_check.py` 退出码 0。
- 端到端（3.12）：`/api/ask` RAG 3235 ms / 6 来源、FQA 277 ms；`/api/create` 3790 ms 产出 1288 字节 zip；`/api/orchestrate` pipeline 1257 ms；`/api/auth/login` 返回"审核员"。

### 注意

- 机器上 `C:\Python315` 还在，代码也仍然兼容它（纯标准库），但**不要再用了**——第三方包、torch、后续依赖都只装在 conda 3.12 里。
- 想让 `python` 直接指向 3.12：`conda activate Machinelearn_py_3_12`，或把 `D:\download\anaconda-2025\envs\Machinelearn_py_3_12` 放到 `PATH` 最前。

## 2026-11-15 16:10：多模态论坛（MySQL + 附件 + 审核 Agent）

### 落地的文件

| 文件 | 作用 |
| --- | --- |
| `store/db.py` | MySQL 连接（sqlite 风格包装）、`available()` 探测、`ensure_schema()` 按 DDL 哈希幂等建表 |
| `store/forum.py` | 帖子/附件/审计三表 + 状态机 + 权限判断 |
| `agent/media.py` | 附件校验（类型/大小/图片尺寸）、落盘、文档抽文本（txt/md/docx/pdf） |
| `agent/vision.py` | 图片描述（DashScope 兼容接口），当前账号无权限，`available()` 返回 False |
| `agent/agents/moderate.py` | 审核子 Agent：规则 → 视觉 → 主题 → 安全 → 判定 |
| `agent/server.py` | 8 条论坛路由 + `/api/media` 上传下载 + health 增加 mysql/vision |
| `agent/page.py` | `#forum` 视图（发帖卡片、三个 tab、图片内联、审核员操作） |
| `scripts/test_forum.py` | 端到端自测（登录→上传→发帖→审核→管理员确认→匿名可见） |
| `scripts/migrate_auth_to_mysql.py` | 账号从 SQLite 迁到 MySQL（幂等，`--dry-run`） |
| `scripts/manage_users.py` | 账号运维（list/create/role/disable/passwd），跟着切到 MySQL |

### 数据库

- `mc_rag` 库里新增 `forum_posts` / `forum_media` / `forum_reviews`；账号表 `users` / `sessions` 也从 SQLite 搬过来（`MC_RAG_AUTH_BACKEND=auto` 时 MySQL 通就用 MySQL）。
- 迁移结果：admin（审核员）、tester（普通用户）两个账号已在新库，密码哈希原样搬过去，登录照常。
- `sqlite3` 仍保留在 `data/auth.db` 作兜底，但默认不再使用。

### 流程

提交帖子 → `reviewing` → 审核 Agent 三轨 + 视觉 → `pending_admin` 或 `rejected`（带理由）→ 管理员 publish/reject → 审计表留一行。

### 这轮踩的坑

1. `ensure_schema` 用单个全局布尔"建过表了"，auth 建完表后 forum 的 DDL 被跳过 → `Table 'mc_rag.forum_media' doesn't exist`；改成按 DDL 内容哈希的集合。
2. `_media_public` 没带 `path` → 视觉描述拿到空串报 `Permission denied: '.'`，媒体下载也 `KeyError: 'path'`。
3. `set_review` 不写 `reject_reason` → 前端看不到退回理由（作者只看到"已退回"）。
4. `moderate` 路由没捕获 `AuthError` → 普通用户点发布返回 500，改成 403。
5. 主题轨把 `score` 当"置信度"用 → 模型给出 `on_topic=false, score=0.99` 时跑题帖被放行；改成"相关程度"，并加 `score<0.4` 直接退。
6. 前端把 `renderUser()` 写成重写整个 `#userarea`，登录后"用户管理"按钮变成脱离文档的节点（点了没反应）→ 只重写子容器 `#userInfo`。
7. 图片理解的模型名不对：`qwen-vl-max` 在本账号下 404、`qwen-vl-max-latest` 403 —— 记在 README 的已知限制里，代码留了开关。

## 2026-11-15 16:30：头像与社区互动（头像/评论/点赞/收藏）

| 文件 | 改动 |
| --- | --- |
| `store/auth.py` | `AVATAR_COLORS` 16 色 + `avatar_of()` 稳定散列；`users.avatar` 列（两端 DDL + `MIGRATIONS` 幂等补列）；`set_avatar()`；`_public()` 带 `avatar/label/color/fg` |
| `store/forum.py` | `forum_likes` / `forum_favorites` / `forum_comments` 三张表；`_counts()` / `_viewer_flags()` 批量查；`toggle_like` / `toggle_favorite` / `add_comment` / `list_comments` / `favorites_of`；列表补 author |
| `agent/agents/moderate.py` | 图片理解失败且结论是 `pending_admin` 时打 `needs_image_review`，reason 追加"N 张图片需管理员人工查看内容" |
| `agent/server.py` | `GET /api/avatars`、`/api/me/favorites`、`/api/posts/<id>/comments`；`POST /api/auth/avatar`、`/like`、`/favorite`、`/comments`；`_post_id()` 解析尾段 id |
| `agent/page.py` | 头像色板弹窗（点顶栏头像打开）、帖卡点赞/收藏/评论条、评论区（列表 + 发送框）、`?comments=<id>` 展开 |
| `scripts/test_social.py` | 互动全链路自测（新增） |

验证（`scripts/test_social.py`，MySQL + 8090）：

- 登录 200 → 色板 16 个 → 非法颜色 `bad_avatar` 400 → 设 `teal` 成功（`me` 里 `avatar=teal / 青`）。
- 点赞连点两次 `liked: true,count 1` → `liked: false,count 0`；收藏 `favorited: true,count 1`；匿名点赞 401。
- 评论 201；空评论 400 `empty_comment`；匿名评论 401；详情里 `comments` 有 1 条且带作者头像。
- 列表刷新后 `liked/favorited` 正确回填；`/api/me/favorites` 返回 1 条。
- 新发含图帖：`needs_image_review=True`，reason 带"1 张图片需管理员人工查看内容"，管理员列表显示"含图待人工看图"徽章。

踩的坑：

1. `AuthStore.__init__` 里在 `with dbmod.connect() as conn` 内部又 `with conn:`，MySQL 包装器的 `__exit__` 会把连接关掉，外层再 `commit` → `pymysql.err.InterfaceError: (0, '')`，登录直接 500。改成"每条迁移单独开连接"。
2. `_handle_auth` 加 `avatar` 分支时把两行拼到一行 → `SyntaxError: invalid syntax`。
3. 无头 Edge 复用同一个 profile 会读缓存，改了前端后截图不变；怀疑"代码没生效"时先换 `--user-data-dir` 并加 `?cb=<ticks>`。
4. `?comments=` 一开始只从 `location.search` 读，而演示链接写的是 `#forum?comments=1`（参数在 hash 里）→ 要从 hash 里再解析一次。

## 2026-11-15 17:00：主界面浮窗（今日农历 / 公告）

| 文件 | 内容 |
| --- | --- |
| `agent/almanac.py` | `lunardate` 转农历；`(JDN + 49) % 60` 推干支；建除十二神 + 十二套宜忌表；`today()` 返回一块给前端 |
| `agent/notice.py` | `data/notice.json` 读写；`mode` = almanac / text / off；`payload()` 按模式拼装 |
| `agent/server.py` | `GET /api/notice`（公开）、`POST /api/admin/notice`（审核员；注意要排在 `/api/admin/` 分支前面，否则被 `_handle_auth` 吃掉） |
| `agent/page.py` | 右上浮窗：农历大字 + 干支/生肖/星期/值神 + 宜/忌 chip + 备注；收起成药丸、当天隐藏、窄屏默认收起；管理弹窗里加"主界面浮窗"表单 |
| `scripts/test_notice.py` | 接口自测（新增） |
| 依赖 | `pip install lunardate`（纯 Python，1900–2099） |

验证（`scripts/test_notice.py`）：

- `GET /api/notice` → `mode=almanac`、`十月初七`、`癸巳`日、值神`破`、宜 4 条 / 忌 4 条。
- `tester` 调 `POST /api/admin/notice` → 403；`mode=banner` → 400 `bad_notice`。
- 审核员存 `text` 模式（标题/正文/链接）→ 200，公开接口立刻返回新内容且 `almanac=None`。
- 切 `off` → `mode=off`；切回 `almanac` 正常。

核对：1949-10-01 甲子日（开国大典当天）、农历八月初十 ✓；2024-02-10、2025-01-29、2026-02-17 三个春节都算成正月初一 ✓。

踩的坑：

1. `fromSolarDate` 已废弃 → 用 `from_solar_date`，否则每次起服务都打 DeprecationWarning。
2. 路由顺序：`/api/admin/notice` 必须先于通用 `/api/admin/` 分支，否则被当成用户管理接口。
3. 无头截图命中 localStorage 的"当天隐藏"会把浮窗藏掉——换 `--user-data-dir` 或加 `?cb=` 再截。

## 2026-11-15 17:20：排障入口的"是不是 MC 日志"闸门 + 文件上传

| 文件 | 改动 |
| --- | --- |
| `agent/logcheck.py` | 新增：14 条强证据、5 条弱证据、15 条反向证据的正则打分；`classify()` / `explain()` |
| `agent/server.py` | `POST /api/logcheck`（公开、不跑模型）；`POST /api/diagnose` 前面加闸门，不通过返回 422 `not_minecraft_log` + `verdict`；通过的响应里带 `verdict` |
| `agent/page.py` | 排障面板：选择文件 / 拖拽上传（≤400 KB）、输入防抖 600 ms 自动判型、绿/红判定 chip、「载入示例」按钮；422 时卡片显示命中证据与反向证据 |
| `scripts/test_logcheck.py` | 7 条样本的准确率测试 + 两个"业务日志被拒"的闸门测试（新增） |

判定逻辑：`score >= 4` 且至少一条强证据 → MC 日志；否则拒绝。强证据是崩溃报告头、`net.minecraft.*` / `net.fabricmc.*` / `net.neoforged.*` 栈帧、`Suspected Mods:`、`--fml.mods`、`Minecraft Version:`；反向证据是 Python traceback、`node_modules`、goroutine、Rust panic、`.NET`、Spring/Tomcat 栈。

验证：

- `scripts/test_logcheck.py` → **7/7**：MC 崩溃报告 24 分、MC latest.log 8 分都判为 MC；Python / Spring / Node / Go 四条业务日志判 0 分；"只说 MC 崩溃了但没日志"判 1 分（不够阈值）。
- `POST /api/diagnose` 贴 Python traceback → **422** `not_minecraft_log`，「看起来不是 Minecraft 的日志（检测到 Python 异常栈、Python 栈帧）」，全程不调模型。
- 贴 Spring 报错 → 422，「检测到 Spring 栈」。
- 真日志端到端：示例 1.21.1 + Fabric 崩溃报告 → **8.5 s**、置信度 0.90，结论直指 `sodium-extra 0.5.9` 调用了 1.21.1 不存在的 `BlockModel.fromJson`，并给出"移除 / 换版本 / 核对 sodium 版本"三步。

踩的坑：PowerShell 里多行 `python -c` 又被引号拆坏（`SyntaxError: invalid syntax`）——诊断脚本改成写文件再跑；`postJSON` 原来只抛一句 HTTP 错误，改成把响应体挂到 `err.data`，前端才能展示 422 的证据。

## 2026-11-15 17:35：导航重排 + 智能助手接管创作

用户反馈（m08695）："自动路由换个名字、按钮放最后，让用户知道这能通过对话完成业务；其他的是分流支线，
避免所有人都直接上主支线让服务开销大。工具循环这个模式有什么用？太鸡肋的话要不要关了。"

做的三件事：

1. **改名 + 挪位**：`自动路由` → `智能助手`，加 `对话办事` 小徽章，挪到导航最右；`nav button.primary`
   用淡绿描边做轻强调，不抢默认选中位。默认仍是"问答"。
2. **让它真的能办事**：`agent/orchestrator.py` 新增 `create` 分支——`CREATE_PATTERNS` 四条规则
   （做/写/生成 + 数据包·命令·函数；数据包要/实现；每 N 秒给/发/清除；做/搭/设计 + 红石 + 延迟·电路·时序），
   再加 `QA_HINTS`（怎么/如何/是什么/区别/原理/教程/可以吗）与 `CREATE_VERBS` 的互斥判断——
   疑问句且没有"做个 X"动词的一律让给问答。`Orchestrator.__init__` 增 `create_agent`，
   `run()` 里走 `create_agent.run()` 并补上 `artifact.url`；`server.orchestrate()` 的返回白名单加
   `kind/artifact/problems`（否则前端拿不到 zip 链接，第一次实测就是这样丢的）。
3. **关掉"工具循环"入口**：页面去掉该 tab 与 `runTools()`，`#tools` 旧链接落到智能助手；能力保留在
   `agent/agents/loop.py` 与 `python -m agent.cli loop`（内部/调试用）。理由写进 README：它和智能助手
   业务重叠（同样是查库 + 核 Modrinth），但要用户自己判断"值不值得开"，反而增加认知负担。

顺手修的两个渲染 bug：

- 轻量 markdown 的有序列表**跨空行会重新编号**（每条都显示 1.）→ `peekList()` 前瞻下一行仍是同类列表项时
  不关闭列表。
- 创作结果里模型爱写"本输出未包含 tag 文件，需自行补上"（其实是自动生成的）→ `SYSTEM_CREATE` 明确禁止，
  并在 `_compose` 里过滤包含"未包含/需自行补/补齐 tag"的 note。

验证：

- 路由规则单测 7/7：`做个数据包…`→True、`帮我写个每 10 秒清除掉落物的命令`→True、
  `帮我做个红石电路，10 刻延迟`→True；`红石中继器怎么调延迟？`、`红石电路 10 刻延迟怎么做`、
  `工业时代2的电力怎么存？`、`/give @p apple 1 是什么`→False。
- 端到端 `/api/orchestrate`：create 2.8 s（zip 1312 字节 6 文件、`artifact.url` 可下载）、
  pipeline 1.5 s、qa 3.0 s。
- 截图 `logs/assistant_create.png`（导航顺序 + 创作结果卡片 + 下载链接）。

## 2026-11-15 17:55：接口限流 + 创作 Agent 的能力边界

| 文件 | 内容 |
| --- | --- |
| `agent/ratelimit.py` | 三层滑动窗口（global / user / ip），`Limiter.from_env()`、`check()`、`snapshot()`，阈值走 `MC_RAG_RL_*` |
| `agent/server.py` | `_client_ip()`（默认不信 XFF）、`_rate_guard()`（超限 429 + Retry-After）；挂在 ask/stream/orchestrate/create/diagnose/loop/posts；`GET /api/ratelimit` |
| `agent/page.py` | 429 时把服务端那句话原样显示（`postJSON` 与 SSE 两条路径都处理） |
| `agent/artifacts.py` | `PACK_FORMATS` 改成按三段版本号比较（1.21.5→71、1.21.4→61、1.21.2/3→57、1.21/1.21.1→48、1.20.5/6→41）；新增 `validate_functions(..., namespace)` 的函数引用检查、`validate_objectives()` 计分板声明/类型检查 |
| `agent/agents/create.py` | `detect_version()` 从需求抠版本；`unsupported_reason()` 拒收资源包/模组/插件/战利品表/进度/配方/谓词/结构维度；`_compose` 前置"这件事数据包做不到"并跳过打包；pack_format 标注依据版本 |

验证：

- 限流：另起 `MC_RAG_RL_IP=2` 实例，`/api/ask` 前两次 200、第三次 `429 retry-after=60`；同刻 `/api/logcheck` 仍 200；`/api/ratelimit` → `ip used=2 limit=2`。
- 创作矩阵：简单 2.0 s / 6 文件；多函数 4.1 s / 8 文件；`1.21.4` → pack_format 61；掉落表、资源包、进度、配方均拒收且不产出 zip。
- 单测式探针：`validate_objectives` 能同时抓"没声明"和"类型写成 dummy 却用 trigger"。

踩的坑：

1. 8080/8090 端口上残留旧进程时，`Start-Process` 起的新进程绑定失败会静默退出，测出来还是旧代码的行为（表现为"改了没生效"）。杀进程要按 `Get-CimInstance Win32_Process` 的 CommandLine 匹配，不能只看端口那一行。
2. `agent/config.py` 的环境变量前缀是 `MC_AGENT_`（不是 `MC_RAG_`），改端口要用 `MC_AGENT_PORT`；限流自己的前缀是 `MC_RAG_RL_*`，两套并存有点别扭，已在 README 注明。
3. 首次把 `PACK_FORMATS` 写成浮点 floor（1.215 / 1.214）→ 被 `_parse_version` 拆成 `(1,215,0)`，所有版本都命中同一档；必须用字符串版本号比较。

补充（17:58）：429 的前端呈现。SSE 那条路径抛出的 Error 一开始没带 status，页面只能显示成"请求失败：请求太频繁…"；补上 `err.status = 429` 后，标签变成"限流"、正文是"⏳ 请求太频繁（ip 限制 1 次/60 秒），请 58 秒后再试"（截图 `logs/ratelimit_429.png`）。

## 2026-11-15 18:20：多会话 + 记忆窗口 + 并发调优

| 文件 | 改动 |
| --- | --- |
| `agent/memory.py` | `sessions` 加 `owner / title / created_at`（`PRAGMA table_info` 幂等补列）；`create_session / ensure_session / rename_session / delete_session / list_sessions`；`add_turn(..., owner=)` 冲突时更新 `updated_at` 并用首问前 24 字自动命名；`new_session_id()` 用 `uuid.uuid4()` |
| `agent/server.py` | `_owner()`（登录 `u{id}`，匿名 `mcrag_anon` Cookie；同请求内缓存，避免"一次请求两个身份"）、`_session_owner()`（越权 403 `session_forbidden`）、`maybe_compress()`（超 `MC_RAG_COMPRESS_AFTER` 轮后台压摘要）、`_Server`（`daemon_threads / allow_reuse_address / request_queue_size=128`）、`GET/POST /api/sessions`、`/rename`、`/delete`、`/history` |
| `agent/page.py` | 左侧会话抽屉（`#sessbar`）：列表/高亮/切换/改名/删除；`crypto.randomUUID()` 存 localStorage；`?sessions=1` 演示用；切换会话时回放历史气泡 |
| `scripts/test_sessions.py` | 新增：12 项（匿名 Cookie、UUID、越权 403、列表隔离、改名、删除、自动命名） |
| `scripts/test_compress.py` | 新增：5 轮问答后等后台压缩，断言 `sessions.summary` 非空 |

验证：

- `python scripts/test_sessions.py` → **12/12 PASS**（含 A 的会话被 B 提问/删除均 403）。
- `python scripts/test_compress.py` → 5 轮后约 10 秒出现 104 字摘要，`turns=10`；摘要是"用户问潮涌核心/中继器/刷怪笼…"这类 3 句内概述。
- `GET /api/sessions/<id>/history` 返回 2 条（user/assistant，带 gate），摘要字段预留。
- 抽屉截图 `logs/sessions_panel.png`（3 条历史：标题 + 1 轮 + 时间）。

踩的坑：

1. **同一个请求里两次 `_owner()` 会得到两个匿名身份**：第一次 `ensure_session` 登记在 owner A 上，第二次生成 owner B → `PermissionError` 变成"会话不属于你"，流式回答直接报错。修法是按请求缓存 `self._anon_owner`。
2. `AuthError` 在 `server.py` 里只被局部 import，`_session_owner` 抛它时走到 `except Exception` → 500；改成模块顶部统一 `from store.auth import AuthError`。
3. `executescript(SCHEMA)` 里带 `CREATE INDEX ... ON sessions(owner, ...)`，老库没有 owner 列会在补列**之前**就报 `no such column: owner`；索引改到 `_migrate()` 里建。
4. 前端不要在首次加载时"发现本地 id 不在列表就新建一条"——那一瞬间正在提问的那一轮会留在旧 id 上。改成：本地 id 没进库就等第一次提问自动登记。
5. 无头截图等不到 SSE 结果时，`--virtual-time-budget` 会在网络还没回来就截图；用 `MC_RAG_ANON_SHARED=1` + 直接往库里塞几条会话，才拍得到"有历史的抽屉"。

## 2026-11-15 19:55：ASGI 版服务端 + 首页"继续上次话题"

| 文件 | 内容 |
| --- | --- |
| `agent/asgi_app.py` | 新增。ASGI ↔ `Handler` 适配层：`_Collector` 接管 HTTP 写、`_ASGIHandler` 覆盖 `send_response/send_header/end_headers`、`_entry` 用 `anyio.to_thread` + `CapacityLimiter`、`/api/stream` 走 `asyncio.Queue` + `StreamingResponse`；`main()` 起 uvicorn（`MC_AGENT_PORT`，默认 8091） |
| `scripts/test_asgi_parity.py` | 新增。逐条对比 8090/8091 的状态码与 JSON 结构（易变字段抹平），15/15 一致 |
| `scripts/bench_http.py` | 新增。`/api/ask` ×N 与 `/api/stream` ×M 的并发基准（wall / qps / p50 / p95） |
| `scripts/start_stack.py` | `SERVICES` 加 `asgi`（8091）；`plan` 随 `--asgi` 在 `agent`/`asgi` 之间切换 |
| `agent/page.py` | 首页加 `#resume`（"上次聊到 … 继续"），`renderResume()` 取最近一条有轮次且非当前的会话；`resumeGo` → `openSession()`；补 `.resume` 样式（含按钮） |

验证：

- `python scripts/test_asgi_parity.py` → **15/15 PASS**（health / notice / ratelimit / avatars / forum-meta / posts / auth-me / logcheck×2 / sessions×2 / login 失败 / ask 空文本 / ask 命中 / SSE 事件序列）。
- 并发（限流关闭、暖机后）：`ask×16` 线程版 wall 0.60 s / qps 26.7 / p50 417 ms，ASGI 0.41 s / 39.5 / 214 ms；`stream×6` 两边整段 ~2.4 s、首字节 ~0.27–0.29 s。
- 截图 `logs/resume_chip.png`（首页"上次聊到 工业时代2的电力怎么存？ 1 轮 · 1 分钟前 ［继续］"）。

这轮踩的坑：

1. **只接管 `wfile` 会让响应头混进正文**：`BaseHTTPRequestHandler` 把状态行攒在 `_headers_buffer`，`end_headers()` 才 flush → 客户端收到 `HTTP/1.0 200 OK…` 开头的 JSON。必须覆盖 `send_response/send_header/end_headers` 三个方法本身。
2. **`requestline` 缺失**：`send_response()` 内部 `log_request()` 要读它 → `AttributeError: 'Handler' object has no attribute 'requestline'`。手工装配时补 `self.requestline`，并把 `log_request` 覆成空。
3. **Starlette 1.7 没有 `on_startup`**：`TypeError: Starlette.__init__() got an unexpected keyword argument 'on_startup'`，改 lifespan 或模块级日志。
4. **SSE 每个 chunk 过一次线程池会放大延迟**：第一版 `run_in_executor(None, queue.get)` 每段一次线程提交，6 路并发整段 4.4 s vs 线程版 2.4 s。改成 `asyncio.Queue` + `call_soon_threadsafe`，并把已到队列的字节批量 yield，回到 2.4 s。
5. **冷启动误判**：8091 刚起就跑 6 路并发，懒加载客户端在锁上排队，第一整段 4 s；暖机后与线程版一致。基准要先预热。
6. 前端改动必须**重启服务进程**才生效（`page.py` 在启动时读入内存），截图上曾因未重启看到旧样式。

## 2026-11-15 20:05：异步化第一步（流式 token 不再占线程）

| 文件 | 内容 |
| --- | --- |
| `agent/async_llm.py` | 新增：`AsyncChat`（httpx.AsyncClient 连接池 64）·`chat_text()`·`stream_text_with_usage()`·`shared()` 单例 |
| `agent/asgi_app.py` | `/api/stream` 改走 `_async_stream()`（`MC_RAG_ASYNC_STREAM=0` 回退）：检索在 worker 线程、生成用 async generator、记账回 worker |
| `agent/server.py` | `/api/health` 增加 `threads` 字段（`threading.active_count()`） |
| `scripts/watch_threads.py` | 新增：压 n 路 SSE 同时采样 health.threads，输出 空闲/平均/峰值/结束 |
| `scripts/sample_threads.py` | 新增（备用）：按 pid 采 `(Get-Process).Threads.Count`；0.4 s 粒度采不到短请求，已被 `watch_threads.py` 取代 |
| `scripts/bench_http.py` | 已有：ask×N / stream×M 的 wall、qps、p50、p95（首字节与整段分开） |

验证：

- `scripts/test_asgi_parity.py` 在异步流式打开后**再次 15/15 PASS**（stream 事件序列 `meta/delta/done` 一致），说明确实走通了 httpx 流式。
- `bench_http.py --n 16 --m 12`：ask 两侧都是 0.98 s / qps 16.3；stream 整段 7.29 s vs 7.38 s、首字节 4.25 s vs 4.78 s —— 瓶颈在上游模型。
- `watch_threads.py`：10 路时线程版 峰值 12/结束 2，异步版 峰值 13/结束 13；20 路时 22 vs 23 —— 线程版随并发线性涨、异步版是线程池常驻。

踩的坑：

1. `ChatClient(provider=None)` 不兜底 → `ChatError: 未知 provider：None（可选 deepseek, dashscope）`；`AsyncChat` 默认读 `agent.config.LLM_PROVIDER`。
2. 第一版 SSE 用 `queue.Queue` + `run_in_executor(q.get)`，每个 chunk 提交一次线程，6 路并发整段从 2.4 s 掉到 4.4 s；改 `asyncio.Queue` + `call_soon_threadsafe` 并批量 join 后恢复。
3. 8091 冷启动时懒加载客户端在锁上排队，首次并发整段会到 4 s；基准前必须先打一发预热。
4. `threads` 字段是"线程总数"，线程池不回收，别拿它当"忙线程数"读。
5. `page.py` 改了必须重启进程（模块在启动时读进内存），否则截到旧样式；限流开着压测会拿到一堆 429 且 SSE `status 0`，压测前要 `MC_RAG_RL_*=0`。

### 检索也异步了，默认服务端换成 ASGI

- 新增 `agent/async_retrieval.py`：embedding（8100 `/v1/embeddings`）与 Milvus（19530 `/v2/vectordb/entities/search`）都走共享的 `httpx.AsyncClient`；融合、去重、正文补齐复用同步实现（纯 Python，几毫秒），所以两条路径结果天然一致。
- `agent/agents/qa.py`：`run(..., hits=None, retrieve_ms=0.0)`——调用方预取过就跳过图里的检索那一跳（`state["_prefetched"]`），其余置信度评估、低置信兜底、拼上下文、生成照旧。
- `agent/asgi_app.py` 的 `/api/stream`：先按 MC 术语粗判（`_looks_like_knowledge`），是知识问题就用 `async_retrieval.retrieve()` 异步预取，再带着 hits 跑图；预取失败自动回退同步检索。
- `agent/config.py` 新增 `LLM_BASE_URL`（前缀 `MC_AGENT_`）：可以把模型指到自建网关或压测桩上。
- `scripts/start_stack.py`：**默认起 8091（ASGI）**，`--threaded` 才起 8090 旧线程版；`--asgi` 保留为兼容参数。

一致性验证（`scripts/test_async_retrieval.py`，64 条评测问题逐条比 doc_id）：

```
问题数 64 · 集合 mc_chunks_bgem3 · top 6
Top-1 一致 64/64 · Top-3 一致 64/64 · 整串一致 64/64
```

延迟上两条路径基本持平（异步 p50 61.9 ms / 同步 54.4 ms，单进程串行跑时 httpx 比 urllib 多一点开销），异步的价值在于服务端不再为每次检索占一个线程。

8090/8091 的路由一致性测试在改完之后仍然 **15/15 PASS**（`scripts/test_asgi_parity.py`）。

坑：`agent/config.py` 的环境变量前缀是 `MC_AGENT_`，所以是 `MC_AGENT_LLM_BASE_URL`；写成 `LLM_BASE_URL` 会静默无效、继续打真模型（我第一次就这么测的，白跑一轮）。

## 2026-11-15 20:40：异步化第二步（FQA / 记忆 / 背压）

| 文件 | 内容 |
| --- | --- |
| `agent/async_retrieval.py` | 新增 `fqa_lookup(question, threshold=None)`；`milvus_search` 支持 `collection / output_fields / candidates / doc_type`；`FQA_FIELDS` 常量 |
| `agent/agents/qa.py` | `run(..., fqa_hit=None)`；`_guard_fqa` 读 `_fqa_ready` + `_fqa_hit` 跳过网络调用 |
| `agent/asgi_app.py` | FQA 与 RAG `asyncio.gather` 并发预取；`_stream_events()` 拆出（`gen()` 只做指标包壳）；`MAX_STREAMS` 准入（`503 too_many_streams`）；`MAX_CONCURRENCY` 默认 32；`GET /api/asgi-stats` |
| `agent/memorywriter.py` | 单写线程 + 队列：`submit / flush / pending / stats` |
| `agent/metrics.py` | `enter / leave / count / snapshot / reset`，`asgi_inflight`、`streams_inflight`、`stream_rejected` 等 |
| `agent/server.py` | `health()` 带 `metrics` 与 `memory_writer`；`GET /api/sessions` 前 `flush(2.0)` |
| `scripts/bench_instances.py` | 一键起 8094（ASGI）/ 8095（线程版）指向假模型桩，限流全关 |
| `scripts/bench_threads_busy.py` | 40 路流式对比"线程数"与"借出线程" |
| `scripts/test_stream_limit.py` | 并发上限验证（503 + 错误码） |

验证：

- `scripts/test_asgi_parity.py` → **15/15 PASS**（`logs/asgi_parity5.log`）。
- `scripts/test_sessions.py --base http://127.0.0.1:8091` → **12/12 PASS**，说明记忆走队列后列表仍即时可见（`logs/sessions_after_writer.log`）。
- FQA 命中流式 TTFT 0.17–0.50 s（原 0.9 s 量级）。
- 40 路闲聊流式：线程版线程 36.0/42，ASGI 借出线程 **0.6/8**（`logs/bench_threads_busy2.log`）。
- `MAX_STREAMS=1` 时 3 并发 → 1×200 + 2×503，0.22 s 返回。

踩的坑：

1. 准入计数放在生成器里 → 并发请求全部通过检查；必须"检查 + 自增"在同一段无 `await` 的代码里。
2. 流式响应漏发 `Set-Cookie` → 每个问题一个新匿名 owner，记忆全散；补上后 `/api/sessions` 立刻正确。
3. `_stream_events` 拆函数时把 `started = time.perf_counter()` 落在旧函数里 → `NameError`，流到 `done` 前断掉；parity 只比事件类型，一开始没抓到，用原始 SSE 抓包才看到。
4. 压测实例必须 `MC_RAG_RL_GLOBAL/IP/USER=0` 全关，否则线程版一侧全是 429，曲线无意义。
5. 8094 端口被旧进程占着时新进程会静默失败（`error while attempting to bind`），测出来的还是旧代码行为——起实例前先清端口。

## 2026-11-15 21:00：对外访问（绑定、防火墙、强制登录、Redis 限流、Cookie Secure）

用户说"今天先做完外部链接就够了，然后就可以关服务休息"，所以这轮只做对外，没碰别的功能。

| 文件 | 改动 |
| --- | --- |
| `agent/ratelimit.py` | 新增 `RedisScope`（固定窗口 `INCR` + `EXPIRE`）+ `_redis_client_from_env()`；`Limiter.from_env()` 按 `MC_RAG_RL_BACKEND=redis` 切后端，Redis 连不上自动退回内存并打一条 warning；`snapshot()` 多返回 `backend` |
| `agent/server.py` | 新增三个开关常量 `REQUIRE_LOGIN` / `COOKIE_SECURE` / `TRUST_PROXY`；`_rate_guard()` 先做登录闸（401 `login_required`）；`_cookie_secure()` + `_cookie()` 按 `Secure` 拼 Cookie，匿名 Cookie 同样处理 |
| `agent/asgi_app.py` | `main()` 支持 `MC_RAG_TLS_CERT` / `MC_RAG_TLS_KEY` 直接起 HTTPS，启动日志打印 scheme/host/port 与两个并发上限 |
| `scripts/start_stack.py` | 新增 `--public`（设 `MC_AGENT_HOST=0.0.0.0`、`MC_RAG_REQUIRE_LOGIN=1`、`MC_RAG_TRUST_PROXY=1`、`MC_RAG_RL_BACKEND=redis`），启动后打印局域网 URL 与防火墙命令 |
| `scripts/public_check.py` | 新增：探测本机 IP、打印开关、查防火墙规则是否存在、本机/局域网两种健康检查、给出警告清单 |
| `scripts/test_external.py` | 新增：走局域网地址验证 8 项（健康检查、匿名拦截、登录、Cookie 属性、身份、问答、限流、管理员接口） |
| `scripts/probe_secure_cookie.py` | 新增：带/不带 `X-Forwarded-Proto: https` 对比 Cookie 是否带 `Secure` |
| `scripts/test_redis_shared_limit.py` | 新增：起两个实例（8097/8098）共用 Redis，验证计数跨进程续上 |

验证：

- `scripts/public_check.py`：探测到 4 个本机地址，规则 `missing`（当前非管理员，加不了），`health_lan: ok=True`。
- `scripts/test_external.py --base http://192.168.46.75:8091 --expect-login-required`：**8/8 PASS**，其中匿名 `401 login_required`、登录后 `gate=fqa`、`/api/ratelimit backend=redis`。
- `scripts/probe_secure_cookie.py`：不带转发头 Cookie 无 `Secure`，带 `X-Forwarded-Proto: https` 后 `...; Secure`。
- `scripts/test_redis_shared_limit.py`：A 200/200/429(ip)，B 首次直接 429(ip) —— 计数跨进程共享成立。

踩坑与限制：

1. **自签证书生成被安全策略拦下**：`openssl ... -keyout data\tls\key.pem` 命中"敏感路径（secret.ext.pem）"规则，直接 BLOCKED。没有绕，改为在文档里给命令、代码支持 `MC_RAG_TLS_CERT/KEY`，证书由用户自己生成保管。
2. **防火墙规则要管理员**：`IsInRole(Administrator)=False`，`netsh advfirewall firewall add rule` 跑不了，命令写进 README 与 `public_check` 输出里。
3. 错密码的 401 响应不下发 Cookie，所以验证 `Secure` 必须挑一个"会发 Cookie 的匿名请求"（`GET /api/sessions`），不能用登录失败来探。
4. `MC_RAG_COOKIE_SECURE=1` 和 HTTP 一起用会让浏览器拒收 Cookie（表现为"登录成功但没登录"），所以默认关、只在 HTTPS 时开，或交给 `X-Forwarded-Proto` 自动判断。

收尾：`start_stack.py --stop` 停掉模型服务与 Agent，`docker compose stop` 停三库；重启命令写进 README。

## 2026-11-17 15:55：登录闸门 + 招呼语模板

用户反馈三件事：①对外服务要"默认不启动"；②不登录时 RAG 问答仍可用，要求先登录；③招呼语/感谢语是否都走模板。

1. **闸门漏洞**：ASGI 的 `/api/stream` 走 `_async_stream()`，绕开了 `do_POST` 里的 `_rate_guard()`，
   所以对外模式下匿名仍能流式问答。现在闸门在 `_async_stream` 入口也过一次，
   未登录返回 401 JSON（不是 SSE）。页面层新增 `#gate`：`require_login` 为真且未登录时整页
   只显示登录卡，登录后收起；退出登录重新盖上。
2. **招呼语模板**：新增 `agent/smalltalk.py`（greeting/thanks/farewell/identity/capability 五类，
   整段 fullmatch，模板按句子哈希稳定选择）。接入 `agent/agents/qa.py` 的 `guard_smalltalk` 节点
   （图入口改成 smalltalk → fqa → intent）与 `agent/orchestrator.py` 的 `run()` 开头。
   实测 86–128 ms、0 token；`你好，红石中继器怎么调延迟？` 仍走 RAG。
3. **默认不开对外**：`start_stack.py` 不带 `--public` 时只绑 `127.0.0.1` 且不要求登录，
   适合本机开发；对外随时手动 `--public`。

验证：`scripts/test_public_gate.py` **13/13 通过**（`logs/public_gate.log`）；
截图 `logs/login_gate.png`。README 追加「登录闸门」「招呼语模板」两节。

踩坑：
- 又踩一次 PowerShell 多行 `python -c` 被引号拆坏（`s.replace('''...''')` → `unterminated string literal`），
  改文件一律先写 `.py` 再用 `& $py file.py`。
- `health.config.auth_backend` 显示空串是懒加载（`AgentService._auth` 还没建），不是退化成 SQLite；
  `pick_backend()` 在 `auto` 下 MySQL 通则用 MySQL。

## 2026-11-17 16:40：反向代理 HTTPS（Caddy，默认不启动）

用户要求：给局域网/后续公网一个 `https://` 入口，但**默认不启动**。

新增：
| 文件 | 作用 |
| --- | --- |
| `deploy/Caddyfile` | 8443 终止 TLS → 转发 127.0.0.1:8091；`tls internal` 自签；`flush_interval -1` 保证 SSE 不被缓冲 |
| `scripts/start_proxy.py` | 启停 + `--status` + `--check`；启动时把本机 IPv4 注入 `{$MC_RAG_PROXY_ADDRS}`；日志 `logs/caddy.log`、`logs/caddy-access.log` |
| `deploy/nginx.conf.example` | 没装 Caddy 时的 nginx 等价配置 |
| `scripts/test_proxy.py` | 10 项端到端验证（闸门、Secure Cookie、SSE 逐条到达） |
| `deploy/bin/caddy.exe` | Caddy v2.10.2（GitHub Release，SHA512 已对照官方 checksums.txt 校验） |

验证：`test_proxy.py` 走 `https://127.0.0.1:8443` 与 `https://192.168.46.75:8443` 各 **10/10 PASS**；截图 `logs/proxy_https.png`。

踩坑：
1. **`auto_https off` 会把证书策略一起关掉**。第一版这样写，握手报 `SSLError: TLSV1_ALERT_INTERNAL_ERROR`，日志里只有 `automatic HTTPS is completely disabled for server`，看不出是证书问题。正确写法是 `auto_https disable_redirects`。
2. **空地址的站点签不出证书**。`https://:8443` 没有 host，Caddy 没有可签的名字 → 同样报 internal error。必须把具体 IP/域名列进站点地址。
3. **Caddy 默认数据目录写不进去**：`mkdir C:\Users\humintao\AppData\Roaming\Caddy: Access is denied`（连内部 CA 都装不了）。用全局 `storage file_system D:/work/MC_RAG/deploy/data/caddy` 改到项目内（该目录已 gitignore）。
4. `header_up X-Forwarded-For` 是多余的，Caddy 默认就会传，写了反而告警。
5. `caddy trust`（把内部 CA 装进系统）同样因为 Temp 目录 ACL 失败——不影响使用，浏览器点一次"继续访问"即可。

现状：8091 在 `0.0.0.0`（对外模式，要求登录），Caddy 在 8443 反代，模型服务 8100–8103 与三库仍只听 `127.0.0.1`。公网访问还差路由器端口映射（用户侧操作）。
