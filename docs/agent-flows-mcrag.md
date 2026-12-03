# 参考流程拆解 → MC_RAG 的 Agent 流程设计

> 依据：EduAgent_Pro 六张流程图（总流程 / QA / Resume / Exam / Interview / Pipeline）。
> 目标：不是照抄教育场景，而是把它的**骨架**迁到 Minecraft 场景，并标出我们已有、需补、需改的部分。

---

## 一、参考项目的六个流程，逐个拆

### 总流程：两层前置 + 六类路由 + 统一执行

```
登录 → JWT → 入口分流（专项页直达 / 统一聊天）
                 → 规则前置拦截（模板直答：命中/敏感/黑名单/身份/功能询问）
                 → LLM 意图路由（6 类：问答/批改/简历/面试/多Agent/意图不明）
                 → LangGraph 执行（单 Agent / 多 Agent Pipeline）
                 → SSE（自动重试 → Agent 降级）
```

**可抄的三点**：
1. **规则层在 LLM 之前**，命中就不花 token —— 我们正好有 FQA 直答（150 ms / 0 token）和 BERT 意图门，位置一模一样。
2. **专项页直达**：用户从"试卷批改"页进来就不用再路由 —— 我们的示例卡片可做成"功能直通"，带 `intent_hint` 跳过分类。
3. **意图不明 → 用户追问**（clarify 模式），而不是硬猜。

**要改的一点**：它的路由是 **LLM 6 类**，每次 1–2 s + token。
我们已经有 BERT 二分类（99.6%），可以改成 **BERT 5 类（qa/setup/create/ops/chitchat）+ 置信度低于 0.6 才升给 LLM 兜底**。省钱、且延迟从秒级降到毫秒级。

### QA Agent：置信度三叉 + 低分入待办

```
classify_query
 ├ GENERAL      → 直接 LLM
 ├ GENERAL_WEB  → 联网搜索 → LLM
 ├ VAGUE        → hyde_generate ┐
 ├ COMPLEX      → multi_query   ├→ load memory + embed（并行）→ retrieve(dense+sparse)
 └ 明确          → 直接检索     ┘        → rerank + 置信度
                                          ├ high          → generate_rag
                                          ├ low + 联网开  → web_search → generate_direct
                                          └ low + 联网关  → generate_direct
                                          └ 极低分        → enqueue_pending（入待办池）
                              → save_memory（必要时压缩）
```

**我们已有**：检索（dense+FTS+sparse 三路 RRF）、重排、FQA、意图门、Redis 缓存。
**我们要补**：
- **置信度路由**：检索后算 top1 分数/覆盖率，低分不进生成，直接答"资料不足 + 给相近条目"；
- **低分入待办池**：这是它最妙的一笔——答不上的问题沉淀下来，正好接我们的数据 pipeline（反向补语料 / 造 FQA），形成闭环；
- **memory 并行加载 + 会话压缩**：多轮里把历史摘要和向量化并行做，别串行等。
**我们要防的**：HyDE / 多子查询在我们语料上实测"抬尾压头"（R@3 +4.7 但 R@1 −4.7），必须做成开关，不能默认开。

### Resume Agent：长任务 + 降级 + 状态机

```
文件上传 → review_id → 解析(PyMuPDF) → 文本+规则预筛 → LLM 结构化抽取
         ├ 成功 → 维度抽取 → asyncio.gather 六维并行打分（权重 30/25/15/15/10/5）
         └ 失败 → 标记 failed，保留结果
        → 加权聚合 → 生成报告 → 写库 → 状态 processing → completed/failed → 前端轮询
```

**可抄**：**并行打分 + 权重聚合 + 任务状态机 + 失败也留档**。
**映射**：我们的"数据包生成 / 整合包适配评估 / 版本迁移评估"都是这种长任务——多文件并行生成、按维度打分（正确性/完整性/兼容性）、失败保留半成品。

### Pipeline：质量门控

```
Resume 综合分 > 60 → Interview Agent
综合分 < 60         → 保留结果，终止
```

**映射**：我们的版本迁移 Pipeline 也要门控——兼容性检查不过就别生成迁移方案，省得给用户"看起来能跑其实会崩"的结果。

### Exam Agent：三轨并行 + HitL 冻结

```
解析答卷 → 加载题目元数据 → 三轨并行批改（规则 / LLM 语义 / 代码评估）
        → 汇总 + 薄弱点 → 教师确认（interrupt 冻结，恢复后继续）→ 异步发布 → 学生轮询
```

**可抄**：**三轨并行 = 确定性校验 + LLM + 外部执行器**。
**映射到我们**：数据包/命令生成后要三路验——① JSON Schema 结构校验（确定性）② LLM 对照 wiki 规范复核 ③ 解析器/模拟器跑一遍。三路都过才敢落盘。
**HitL**：落盘、改配置、删模组前 `interrupt()` 等确认，与它教师确认同构。

### Interview Agent：五阶段状态机 + 双轨评分 + 追问上限

```
load_context（初始化 / 加载简历 / 加载题库）
 → 五阶段状态机：warmup(1-4) → tech(4-12) → project(12-14) → closing(2-4) → finished
 → check_stage（阶段推进 + 题数控制）
 → FINISHED? ── 否 → evaluate_answer（LLM 判 + Think Tool 双轨：excellent/adequate/weak/no_answer）
 │                    → generate_response（追问 / 跳过 / 进入下一阶段，同题最多追问 2 次）
 │                    → save_memory（本轮信息 + 阶段进度）→ 回 check_stage
 └ 是 → generate_report（五维评分 + 建议）→ save_report
```

**这是最值得抄的一张图**：它解决的是"多轮对话怎么不跑偏、不无限追问、最后还能出结论"。
我们的**排障 Agent** 天然就是这种状态机（见下）。

---

## 二、MC_RAG 的四个 Agent 流程（据此设计）

### 1. 答疑 Agent（qa）：把现有 RAG 包成图

```
入口
 → FQA 直答（≥0.92，150 ms，0 token）──命中──→ 直接返回（带库内出处）
 → 意图门（BERT 5 类 + 160 词兜底；chitchat → 闲聊，不检索）
 → 加载会话记忆（Redis，超长则摘要压缩）
 → 三路检索（Milvus dense + FTS5 + 可选 sparse）→ RRF + 标题/小节加分
 → 置信度判定
    ├ 高 → 生成（带 [n] 引用）→ 校验引用编号 → 回写记忆
    ├ 中 → 生成 + 明确"资料不足的部分"
    └ 低 → 不入生成，回"没查到，给你这几个相近条目"，并把问题写入待办池
```

### 2. 排障 Agent（setup）：五阶段状态机，抄 Interview 的骨架

```
load_context（读用户环境：版本/加载器/显卡/内存；读已有日志）
 → S1 收集：缺什么问什么（一次只问 1–2 个问题，最多 3 轮）
 → S2 定位：工具链解析日志（parse_crash_log）→ 抽取候选模组/异常类
 → S3 验证：check_mod_compat（Modrinth API 查版本/加载器/依赖）→ 交叉核对
 → S4 修复：给分步方案（禁用 X / 换版本 / 调 JVM 参数），每步带"验证方式"
 → S5 收尾：出诊断报告（根因 / 处置 / 预防），落库
     每阶段：evaluate（是否已定位 / 信息是否够）→ 不够则追问（同题最多 2 次）→ 够则推进
```

### 3. 创作 Agent（create）：需求 → 方案 → 生成 → 三轨校验 → 交付

```
S1 澄清（版本/玩法/限制条件，如"不用村民"）
 → S2 方案：检索机制 → 设计（工具：calc_redstone 算时序/延时）
 → S3 生成：材料清单 BOM / 命令 / 数据包多文件（并行生成）
 → S4 三轨校验：JSON Schema + LLM 规范复核 + 解析器干跑
 → S5 HitL：展示 diff + 安装路径 → 用户确认 → 写入沙箱目录 → 返回文件路径
```

### 4. 开服运维 Agent（ops）：向导 + 诊断 + 危险动作确认

```
S1 选型（核心/版本/插件清单）
 → S2 生成配置（server.properties / 启动脚本 / 权限树）
 → S3 静态校验（端口冲突、内存超限、插件版本不匹配）
 → S4 HitL 确认 → 写文件 / 给执行命令（不代跑）
 → S5 事后：产出"下一步 checklist"（备份、白名单、监控）
```

### Orchestrator 路由

```
规则层：FQA 命中？敏感/越权？功能直通（前端带 intent_hint）？
 → BERT 5 类（qa/setup/create/ops/chitchat），置信度 < 0.6 → LLM 兜底分类
 → 单 Agent 直达 / Pipeline（new_version_migration、modpack_build、troubleshoot、learn）
 → SSE 流式（节点级进度：正在解析日志… 正在查兼容性… 正在生成修复方案…）
```

---

## 三、六张图里我认为最该抄的四个点

1. **低置信度入待办池**（QA 的 `enqueue_pending`）——把失败问题变成数据飞轮，我们正好有造数/评测流水线。
2. **五阶段状态机 + 追问上限**（Interview）——多轮 Agent 不跑偏的关键，比"让 LLM 自由发挥"稳得多。
3. **HitL interrupt 冻结/恢复**（Exam）——危险动作必须能暂停等确认，且状态可持久化（我们用 Redis checkpointer）。
4. **质量门控 Pipeline**（Resume→Interview 的 60 分线）——前序不达标就不进下一步，避免"看似完成实则不可用"。

## 四、两个我不建议照抄的点

1. **LLM 6 类路由**：我们 BERT 毫秒级、99.6%，别为了"看起来像 Agent"每问都花 1–2 s。改成 BERT 先行 + LLM 兜底。
2. **默认开 HyDE / 多子查询**：我们实测在中文 Minecraft 语料上"抬尾压头"，citation_hit 73.4% → 70.3%，必须默认关、按场景开（如"帮我对比 A 和 B"这种才开子查询）。
