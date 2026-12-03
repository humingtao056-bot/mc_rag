# MC_RAG → MC_Agent：升级方案

> 参考：`D:\work\EduAgent_Pro`（LangGraph 多 Agent + Orchestrator + MCP）。飞书流程图链接需要登录，我没能读取，以下按 EduAgent_Pro 的实际代码与 README 对齐。
> 现状：19 天数据 + 75935 切片 + 五服务（8100 向量 / 8101 重排 / 8102 意图 / 8103 稀疏 / 8080 API）+ 全量评测（R@1 57.8% / R@10 93.8% / MRR 0.694，citation_hit 73.4%，检索 p50 66 ms）。

---

## 一、先说结论：RAG 只是 Agent 的一个工具

我们现在的系统是"一问一答 + 引用"，本质是**单步**：检索一次、生成一次。
Agent 化要加的是**多步决策**：拆任务 → 选工具 → 观察结果 → 再决定下一步 → 必要时问人。

因此升级不是重写，而是**在现有检索服务外面套一层"会规划、会调工具、有状态、能确认"的壳**。我们已经把检索做成了 HTTP 服务，这层壳可以独立进程跑，零改造复用。

---

## 二、能做的业务（按"谁掏钱 / 谁有痛点"排序）

### 1. 配装 & 排障 Agent（玩家侧，最痛、最适合 Agent）

玩家最高频的三个问题，RAG 答不好，Agent 能闭环：

| 需求 | Agent 要做的动作链 |
| --- | --- |
| "我这台 4060 笔记本能玩什么光影" | 问清 GPU/内存/版本 → 查 Modrinth 光影的 `game_versions`/`loaders` → 按我们语料的性能对比检索 → 给 3 个档位方案（含下载链接） |
| "游戏一进世界就崩" | 让用户贴 `crash-report`/`latest.log` → 解析堆栈定位模组与异常类 → 检索该模组的已知冲突 → 交叉验证（版本、加载器、Java）→ 给"禁用 X / 换 Y 版本 / 调 -Xmx"的**分步修复**，每步可验证 |
| "TPS 掉到 8 怎么救" | 问清核心（Paper/Fabric）与插件列表 → 按"实体/区块/红石/漏斗"四类检索诊断 → 给 `/spark`、`/timings` 的排查命令 → 产出配置建议 |

**为什么适合 Agent**：输入是不确定的日志，需要多轮追问、工具调用（读日志、查兼容性）、状态保持（记得前面说过的模组）。RAG 单步做不到。
**商业形态**：社区/QQ 群机器人、服务器售后工单、付费"装机顾问"。

### 2. 创作 Agent（创作者侧，最能体现"会干活"）

| 需求 | Agent 动作链 |
| --- | --- |
| "给我一个 1.20 全自动甘蔗农场，不用村民" | 检索红石机制 → 设计（漏斗/侦测器/活塞）→ **算时序**（工具：tick 计算）→ 材料清单 BOM → 分步搭建 + 每步验收标准 |
| "写个自动合成台的数据包" | 检索 `recipe` JSON 结构 → 生成 `data/<ns>/recipe/*.json` + `pack.mcmeta` → **用 JSON Schema/结构校验器自检** → 落盘到沙箱目录 → 给安装路径 |
| "这条 /execute 命令为什么报错" | 解析命令语法（我们语料里大量 `<target>`/`<position: x y z>` 原文正好是语法知识）→ 定位槽位错误 → 给修正版 → 用命令校验器验一遍 |

**为什么适合 Agent**：产出物是**文件/命令**，必须"生成 → 校验 → 修正"闭环，这是 Agent 的强项，也是纯 RAG 永远给不出的东西。
**商业形态**：创作者工具（Web 工作台）、整合包作者外包、教程作者加速器。

### 3. 开服运维 Agent（服主侧，单价最高）

- 开服向导：选 Paper/Fabric/NeoForge → 生成 `server.properties`、`eula.txt`、启动脚本、systemd unit、备份与白名单策略
- 插件配置：LuckPerms 权限树、WorldGuard 区域、PlaceholderAPI、EssentialsX —— 直接产出可落盘配置文件
- 版本升级评估：新版 wiki 页 → 变更摘要 → 列出"受影响的本服插件/模组/教程"

**必须 HitL**：写文件、删模组、改配置都是危险动作，Agent 只能"提议 + 等确认"，与 EduAgent 的教师确认环（`teacher_review` 的 `interrupt`）同构。
**商业形态**：开服服务商、服务器托管增值服务。

### 4. 答疑 Agent（我们已有，升级为多轮 + 工具）

在现有 `ask.py` 基础上加：多轮记忆（Redis checkpointer）、追问澄清、工具（检索 / 抓 wiki 页 / 查版本 / 计算器）、"不确定就承认 + 给下一步"。
**商业形态**：社区机器人、官网问答组件、Discord/QQ 插件。

### 5. 教学 Agent（B 端，最接近 EduAgent_Pro 原场景）

Minecraft 教育版/编程课：给知识点 → 生成"任务卡 + 步骤 + 检查标准" → 学生提交截图/代码 → Agent 批改给反馈（对应 EduAgent 的 Exam + Resume 双 Agent）。
**商业形态**：少儿编程机构、学校信息课。这条要接教育版账号体系，落地成本最高，建议放最后。

### 6. 知识库 API（B 端基础设施）

把我们五件套包成 **MCP Server** 暴露出去：`search_kb`、`fetch_wiki`、`check_mod_compat`、`get_version_changes`。
别人（或我们自己的 Agent）都能接，等于把"数据资产"变成"可售卖的工具"。

---

## 三、建议的 Agent 形态：4 个 Agent + 1 个 Orchestrator

对齐 EduAgent_Pro 的"四类重复业务 → 四个独立 Agent"：

```
用户 → FastAPI/SSE → Orchestrator（意图路由 + 澄清 + Pipeline）
                         ├── qa       答疑 Agent      （已有 RAG 内核）
                         ├── setup    配装排障 Agent  （crash log / 兼容性 / 性能）
                         ├── create   创作 Agent      （红石 / 命令 / 数据包）
                         └── ops      开服运维 Agent  （配置 / 诊断 / 危险操作确认）
                                     ↓
                         MCP 工具层：search_kb / fetch_wiki / modrinth / calc / validate / fs
```

**四个 Pipeline**（多 Agent 串联，前序输出注入后序）：

| Pipeline | 链路 | 场景 |
| --- | --- | --- |
| `new_version_migration` | 版本分析 → 兼容检查 → 教程更新 → ops | "1.21 出了，我的服要升" |
| `modpack_build` | setup 选型 → create 配方/任务 → 校验 | 整合包作者从 0 到可玩 |
| `troubleshoot` | setup 诊断 → create 修复脚本 → ops 落地 | 崩溃 → 修复 → 验证 |
| `learn` | qa 讲解 → create 练习 → 判分 | 教学场景 |

---

## 四、技术映射（EduAgent_Pro → MC_RAG）

| EduAgent_Pro | 我们怎么做 | 备注 |
| --- | --- | --- |
| `backend/core/knowledge_base.py` | 复用 `retrieve/pipeline.py`（三路 RRF + 加分） | **零改造**，我们指标比它高（R@10 93.8%） |
| `backend/core/reranker.py` | `rerank/client.py` 的 `LocalReranker`（8101） | 已有，但默认关（实测抬尾压头） |
| `backend/core/query_classifier.py`（MiniLM） | 我们的 BERT 意图分类器（8102，99.6%） | 换成一个"路由分类器"，标签从 2 类扩到 5 类（qa/setup/create/ops/闲聊） |
| `backend/core/orchestrator.py` | 同样结构：`ExecutionMode{single,pipeline,clarify}` + 懒加载图 + 统一 `AgentRequest/AgentResponse` | 可直接照抄骨架 |
| `backend/agents/*/graph.py` | LangGraph `StateGraph` + 条件边 | qa 图我们已有等价逻辑，包进去即可 |
| `backend/core/memory.py`（MemorySaver） | Redis checkpointer（我们已有 `store/redis.py`） | 多轮 + 断点续跑 |
| `backend/mcp/*_server.py`（FastMCP） | 新增 `mcp/knowledge_base_server.py`（包我们 5 个服务）+ `modrinth_server.py` + `wiki_server.py` | 一行 `@mcp.tool()` 暴露 |
| `backend/core/retry.py`（三层兜底） | 照抄：重试 → Agent 降级（答不了就给检索结果）→ 系统兜底 | 我们已有重试，缺"降级文案" |
| HitL（`teacher_review` interrupt） | `interrupt()` 用在写文件/改配置/删模组前 | 关键差异点 |
| Langfuse 可观测 | 先用我们自己的 JSONL 日志 + Langfuse 可选接入 | 不阻塞 |

**依赖问题（重要）**：我们现在是纯标准库 + Python 3.12（装不了包）。Agent 层需要 `langgraph`/`fastapi`/`mcp`。
两条路：

1. **（已采用）全栈统一在 conda Python 3.12 环境**（`D:\download\anaconda-2025\envs\Machinelearn_py_3_12`）：它 pip 可用、带 torch，模型服务与问答/Agent 服务同一个解释器，只靠 HTTP 端口分工。
2. 全量迁到 3.12 一个环境 —— 干净但要重跑一遍依赖验证。

---

## 五、路线图

| 阶段 | 内容 | 产出 | 估时 |
| --- | --- | --- | --- |
| **P0 骨架** | `agent/` 包：`state.py`/`tools.py`/`graph.py`/`llm.py`；把现有检索包成 3 个 tool；qa Agent 上多轮 + SSE | 一个能多轮、能调工具的答疑 Agent，接口 `/agent/chat` | 2–3 天 |
| **P1 排障** | `parse_crash_log`、`check_mod_compat`（Modrinth API）、`fetch_wiki` 三个工具 + setup Agent 状态机 + HitL | "贴日志 → 诊断 → 修复建议"闭环 | 3–4 天 |
| **P2 创作** | `validate_json`（数据包 schema）、`calc_redstone`、`write_file`（沙箱）+ create Agent | 生成可用的数据包/命令/材料清单 | 3–4 天 |
| **P3 编排** | Orchestrator + 路由分类器（5 类）+ 2 条 Pipeline + 任务级评测集（30 条场景） | 多 Agent 串联 + 可量化的任务成功率 | 3 天 |
| **P4 前端/运营** | 前端多 Agent 页面（复用现有单页改造）、历史会话、反馈按钮；MCP Server 对外 | 可演示、可交付 | 3 天 |

**先做 P0+P1**（约一周），就能拿"崩溃诊断闭环"当 Demo —— 这是最能说明"Agent 不只是 RAG"的场景。

---

## 六、评测怎么做（别只测召回）

现有 64 条召回评测不够看，Agent 要三层：

1. **工具层**：每次调用的参数正确率、无效调用率
2. **任务层**：30–50 条场景（"我的 1.20.1 Fabric 崩溃日志如下…"）→ 人工/LLM 裁判判"是否解决问题"
3. **体验层**：轮次数、平均耗时、是否需要用户重复描述

---

## 七、风险与坑

- **危险动作**：写文件/改配置/删模组必须 HitL，且落盘限定沙箱目录（EduAgent 的 `teacher_review` 就是范式）
- **工具幻觉**：模型会编造 Modrinth 版本号 → 工具返回必须结构化校验，未知就返回 `not_found`
- **多轮状态膨胀**：Redis checkpointer 要设 TTL，长会话摘要压缩
- **数据时效**：wiki 天天更新，检索结果要带 `revision_id` + 抓取时间，"过期就提示"
- **成本**：多步 Agent 的 token 是单轮 RAG 的 3–10 倍，需要"简单问题走 FQA 直答（150 ms / 0 token）"这条捷径先挡一层

---

## 八、一句话定位

> 别人做的是"Minecraft 百科问答"，我们做的是"**能替你动手的 Minecraft 助手**"：会查资料、会读日志、会算时序、会写数据包、会在动手前问你一句。
