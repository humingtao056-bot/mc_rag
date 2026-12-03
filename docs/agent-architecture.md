# MC_RAG Agent 整体结构

> 这份文档只讲"骨架"：请求从哪进来、被谁分流、每个子 Agent 内部有哪些节点、数据落在哪。
> 图都是 Mermaid，GitHub / VS Code / Typora 都能直接渲染；文末附"哪些做完了、哪些还没做"的诚实盘点。

---

## 1. 总览：一个入口，四个子 Agent

```mermaid
flowchart TD
    U["浏览器 / curl<br/>agent/page.py 单页工作台"] -->|HTTP / SSE| S

    subgraph S["服务端（两个实现，同一套路由）"]
        direction LR
        A1["8091 ASGI<br/>agent/asgi_app.py<br/>Starlette 适配层"]
        A2["8090 线程版<br/>agent/server.py<br/>ThreadingHTTPServer"]
        A1 -.同一份 AgentService.-> A2
    end

    S --> G{"入口分流<br/>（用户自己选 or 智能助手判断）"}

    G -->|"问答"| QA["QA 子 Agent<br/>agent/agents/qa.py"]
    G -->|"贴日志"| SU["排障子 Agent<br/>agent/agents/setup.py"]
    G -->|"要数据包/命令/红石"| CR["创作子 Agent<br/>agent/agents/create.py"]
    G -->|"发帖"| MO["审核子 Agent<br/>agent/agents/moderate.py"]
    G -->|"智能助手"| OR["编排器<br/>agent/orchestrator.py"]

    OR -.规则/LLM 路由.-> QA
    OR -.崩溃特征.-> SU
    OR -.创作特征.-> CR
    SU -.诊断完再补知识.-> QA

    QA --> K[("知识层")]
    SU --> K
    CR --> K
    OR --> K

    subgraph K["知识层与模型服务"]
        direction TB
        K1["Milvus 19530<br/>mc_chunks_bgem3 75935 块<br/>mc_fqa 5923 问答对"]
        K2["FTS5 trigram<br/>data/fts.sqlite3"]
        K3["MySQL 3307<br/>documents/chunks/forum_*"]
        K4["Redis 6379<br/>精确 query 缓存"]
        K5["8100 embed(bge-m3) · 8101 rerank · 8102 intent · 8103 sparse"]
        K6["DeepSeek / dashscope<br/>生成 + 裁判"]
    end

    K1 --> K5
    K2 --> K3
    CR -->|zip 产物| ART["data/artifacts/"]
```

**一句话**：四个子 Agent 各自是一张"有向图"，共用同一套检索与模型服务；编排器只做"该派谁去"的判断，不替子 Agent 干活。

---

## 2. 一次对话请求的时序（流式）

```mermaid
sequenceDiagram
    autonumber
    participant B as 浏览器
    participant S as 8091 ASGI
    participant MW as MemoryWriter<br/>（单写线程）
    participant AR as async_retrieval
    participant AG as QA 子 Agent
    participant LLM as 上游模型

    B->>S: POST /api/stream {question, session_id}
    S->>S: 限流三层（global/user/ip）<br/>+ 流并发上限（32）
    S->>S: 归属校验 _session_owner()<br/>（首次会下发 mcrag_anon Cookie）
    par 两路并发预取
        S->>AR: fqa_lookup(question)
        AR-->>S: 命中 0.99 / null
    and
        S->>AR: retrieve(question)（embed + Milvus）
        AR-->>S: 候选块
    end
    S->>AG: run(..., hits=, fqa_hit=)
    AG-->>S: messages（含 [n] 角标上下文）
    S-->>B: event meta（gate/confidence/sources/trace）
    S->>LLM: 流式 chat（httpx.AsyncClient）
    loop 每个 token
        LLM-->>S: delta
        S-->>B: event delta
    end
    S-->>B: event done（usage / elapsed）
    S->>MW: submit(add_turn + maybe_compress)
    MW-->>S: （异步落库，不阻塞响应）
```

关键点：**生成阶段不占工作线程**（httpx 异步流），**记忆落库不在请求线程**（单写线程排队），**FQA 与 RAG 同时发**（命中就丢掉 RAG 那份）。

---

## 3. QA 子 Agent（知识问答）

```mermaid
stateDiagram-v2
    [*] --> guard_fqa
    guard_fqa --> [*]: 命中 FQA（余弦 ≥ 0.92）<br/>直接返回问答库答案
    guard_fqa --> route_intent: 未命中
    route_intent --> chitchat_prompt: 闲聊/寒暄
    route_intent --> retrieve: 知识问题
    chitchat_prompt --> [*]
    retrieve --> assess: 混合检索（向量+FTS+RRF）
    assess --> low_fallback: 置信度低<br/>（稠密余弦 < 阈值）
    assess --> build_prompt: 置信度够
    low_fallback --> [*]: 明说"资料不足"，不硬编
    build_prompt --> [*]: 返回 messages，由服务层调模型
```

- 置信度用的是**稠密余弦**（`dense_score`），不是融合分——RRF 分会被路数影响，不能当概率看。
- `assess` 会看 top1 的 `dense_score` 与命中数，低于阈值就直接给"没找到依据"，不把问题甩给模型编。
- 意图识别是本地 BERT（8102，验证集 99.6%）+ 关键词兜底，用于区分"闲聊"与"知识问题"。

---

## 4. 排障子 Agent（崩溃日志）

```mermaid
flowchart TD
    IN["用户粘贴 / 上传日志<br/>≤400KB"] --> LC{"logcheck 闸门<br/>agent/logcheck.py"}
    LC -->|"不是 MC 日志<br/>422 not_minecraft_log"| NO["拒收：给出命中特征与反向证据"]
    LC -->|"is_mc=True"| P["parse<br/>版本/加载器/Java/模组清单"]
    P --> C["check_mods<br/>Modrinth 三态兼容性（≤12 个）"]
    C --> KB["search_kb<br/>查这个模组是干什么的/怎么装"]
    KB --> D["diagnose<br/>疑似主因 + 置信度"]
    D --> CO["compose<br/>结论 / 证据 / 分步修复 / 风险等级"]
    CO --> OUT["response.verdict 附在返回体里"]
```

- 闸门是纯正则打分：强证据（崩溃报告头、`net.fabricmc.*`、`Suspected Mods:`…）≥4 分且至少 1 条强证据才算，Python/Node/Go/Spring 的报错会被反向证据压到 0 分。
- 实测：示例日志 8.5 s、置信度 0.90，定位到 `sodium-extra 0.5.9` 与 1.21.1 不匹配导致的 `NoSuchMethodError`。

---

## 5. 创作子 Agent（数据包 / 命令 / 红石）

```mermaid
stateDiagram-v2
    [*] --> retrieve
    retrieve --> generate: 先查语法与示例
    generate --> validate: 产出 draft(functions/commands)
    validate --> repair: 有问题且 attempts < 2
    repair --> validate
    validate --> unsupported: 命中"数据包做不到"<br/>（战利品表/进度/资源包/模组…）
    validate --> package: 静态校验通过
    package --> compose: 打 zip 到 data/artifacts/
    unsupported --> compose: 明说做不到 + 给替代建议
    compose --> [*]
```

三道静态校验（防"模型看起来对、进游戏就报错"）：

1. `pack_format` 按需求里的版本算（1.21.4→61、1.21→48），浮点比较会全落同一档，所以用字符串版本表；
2. `function ns:foo` 引用的函数必须存在、命名空间必须一致；
3. `score ... matches` / `trigger` 用到的计分板必须先 `scoreboard objectives add`，且 `trigger` 要声明成 trigger 类型。

---

## 6. 审核子 Agent（论坛发帖）

```mermaid
flowchart TD
    POST["帖子 + 附件"] --> R["rules<br/>8 条正则：联系方式/广告/外挂/破解/赌博…"]
    R --> M["describe_media<br/>图片尺寸/文档摘要"]
    M --> T["topic<br/>是否与 Minecraft 有关"]
    T --> SF["safety<br/>severity / risk"]
    SF --> DEC{"decide"}
    DEC -->|"高危 或 跑题 或 risk≥0.75"| REJ["rejected"]
    DEC -->|"含图且视觉不可用"| PA["pending_admin<br/>+ needs_image_review"]
    DEC -->|"其它"| PA
    PA --> ADM["管理员确认 → published"]
    REJ --> ADM2["管理员可复核"]
```

硬规则：**Agent 只给建议，永远不自己发布**；发布动作只有 `moderate(publish)` 走管理员权限，且写审计表 `forum_reviews`。

---

## 7. 会话、限流、背压（横切面）

```mermaid
flowchart TD
    REQ["请求"] --> RL{"限流<br/>global 180 / user 40 / ip 12 每分钟"}
    RL -->|超| R429["429 + Retry-After"]
    RL -->|过| OW{"身份归属<br/>登录 u{id} / 匿名 Cookie mcrag_anon"}
    OW -->|"会话不属于你"| R403["403 session_forbidden"]
    OW --> SES["ensure_session → owner"]
    SES --> CAP{"流式并发<br/>streams_inflight ≤ 32"}
    CAP -->|超| R503["503 too_many_streams"]
    CAP -->|过| WORK["worker 线程（anyio 上限 32）"]
    WORK --> MW["MemoryWriter 队列"]
    MW --> DB[("SQLite agent_memory<br/>turns + sessions(summary)")]
    WORK --> MET["metrics：inflight/峰值/拒绝数<br/>GET /api/asgi-stats"]
```

- 记忆窗口：最近 6 轮原文 + 一条摘要；超过 12 轮触发后台压缩，老 turns 不删。
- 限流是**进程内滑动窗口**（重启归零、多进程不共享）——这是已知边界，对外部署时要换 Redis。

---

## 8. 模块职责表

| 目录/文件 | 职责 | 备注 |
|---|---|---|
| `agent/asgi_app.py` | 8091 ASGI 入口（Starlette + anyio 适配） | 默认入口；把同步 handler 塞进线程池，流式走原生异步 |
| `agent/server.py` | 8090 线程版入口 + 全部 HTTP 路由 | 两个入口共用 `AgentService` |
| `agent/orchestrator.py` | 入口分流（规则 + LLM 兜底） | 崩溃≥2 特征→pipeline 0.95；创作词→create 0.88；故障词→0.72 |
| `agent/agents/qa.py` | 知识问答图 | guard_fqa → route_intent → retrieve → assess → prompt |
| `agent/agents/setup.py` | 崩溃诊断图 | parse → check_mods → search_kb → diagnose → compose |
| `agent/agents/create.py` | 创作图 | retrieve → generate → validate ⇄ repair → package |
| `agent/agents/moderate.py` | 发帖审核图 | rules → media → topic → safety → decide |
| `agent/logcheck.py` | "是不是 MC 日志"闸门 | 14 强 / 5 弱 / 15 反证据 |
| `agent/crashlog.py` | 崩溃日志解析 | 版本、加载器、Java、模组清单、异常签名 |
| `agent/artifacts.py` | 数据包生成与静态校验 | 版本→pack_format、命令白名单、括号配平 |
| `agent/async_llm.py` / `async_retrieval.py` | 异步生成 / 异步检索 | httpx.AsyncClient，复用同步实现做融合 |
| `agent/memorywriter.py` / `metrics.py` | 记忆单写线程 / 运行期指标 | 请求线程只入队 |
| `agent/ratelimit.py` | 三层滑动窗口限流 | 进程内 |
| `agent/page.py` | 单页工作台（六个视图） | 改完要重启进程才生效 |
| `retrieve/` | 混合检索、FQA、重排、排序 | FTS5 trigram + Milvus + RRF |
| `store/` | Milvus / MySQL / Redis / SQLite / 认证 | `auth.py` 支持 MySQL 与 SQLite 双后端 |
| `scripts/` | 抓取、切分、向量化、评测、基准、自测 | 30+ 个，均有 `--help` |

---

## 9. 完整性盘点（诚实版）

**已经完整闭环的**

- 数据：19172 篇 / 4490 万字 → 75935 块 → bge-m3 1024 维 + 稀疏倒排 → Milvus。
- 检索：混合（向量 + FTS + RRF + 标题/小节加分）→ 评测 64 条 R@10 93.8%、MRR 0.73。
- 生成：带 `[n]` 引用的回答 + 答案级评测（citation_hit 73.4%）+ 低置信度不硬编。
- 四个子 Agent 都有可运行入口、自测脚本、失败兜底；论坛有审核 → 管理员确认 → 发布 → 评论/点赞/收藏的完整闭环。
- 工程面：限流、背压、指标、多会话、记忆压缩、ASGI/线程双实现、15 项路由一致性回归。

**明确还没做的**

| 缺口 | 影响 | 现在的兜底 |
|---|---|---|
| 对外访问（③） | 只有本机能用 | 方案已写好，等发话 |
| 图片理解 | 含图帖只能人工看 | `needs_image_review` 标记 + 管理员列表提示 |
| 增量索引 | wiki 更新只能全量重建 | 抓取脚本可重跑，成本高 |
| 重排 / 稀疏 / 父块 | 都是"抬尾压头"，默认关 | 参数都留着，可随时打开对比 |
| 限流与记忆是单进程 | 多副本不共享计数 | 进程内滑动窗口 |
| 部署形态 | 没有 systemd/容器编排 | `start_stack.py` 手动拉起七个服务 |
| 自动化测试 | 是脚本，不是 CI | `scripts/test_*.py` 可手动跑 |

**结构上我认为还不够干净的两处**

1. `agent/server.py` 一个文件里既有路由又有业务编排（`AgentService`），再长就该拆 `api/` 与 `services/`。
2. ASGI 版是"适配层"而不是重写：论坛、上传这些同步 handler 仍走线程池，只有问答/流式是原生异步。好处是零重复代码，代价是两套并发模型并存，读代码的人得知道这层。

---

## 附：渲染好的图（PNG）

用 `python scripts/render_mermaid.py --only 1,2,3,4,5,6` 生成（本机 Edge + unpkg 的 mermaid，25 秒左右）：

| 图 | 文件 |
|---|---|
| 总览 | `logs/diagram_1.png` |
| 流式请求时序 | `logs/diagram_2.png` |
| QA 子 Agent | `logs/diagram_3.png` |
| 排障子 Agent | `logs/diagram_4.png` |
| 创作子 Agent | `logs/diagram_5.png` |
| 审核子 Agent | `logs/diagram_6.png` |

## 附：在自己机器上渲染

```bash
# 任选其一
npx -y @mermaid-js/mermaid-cli -i docs/agent-architecture.md -o docs/agent-architecture.html
# 或直接把本文件拖进 VS Code 预览、Typora、GitHub 的 Markdown 视图
```
