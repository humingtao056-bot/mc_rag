# 与参考模板（Rag_qa / mysql_fqa）的逐项对照

参考流程来自两份逐字稿：`Rag_qa逐字稿.txt`（离线建库 + 在线检索）与
`mysql_fqa逐字稿.txt`（高频问答缓存层）。下面按环节对照 MC_RAG 当前实现。

## 一、离线建库

| 环节 | 参考模板 | MC_RAG 现状 | 偏离 | 说明 |
|---|---|---|---|---|
| 文档解析 | PDF/MD + OCR（`OCRDOCLoader`/`OCRPDFLoader`） | 网页 HTML 清洗（MediaWiki / mcmod / Modrinth Markdown） | 合理 | 数据源不同：我们的语料本来就在网页上，没有扫描件 |
| 切分 | **父子块**：子块入库检索，父块给大模型 | 单层「标题感知块」+ 重叠 100 + 短块合并 | ⚠️ 实质偏离 | 缺"子块命中 → 父块上下文"这一步 |
| 向量 | **BGE-M3 稠密 + 稀疏**双向量 | 只有稠密（CLS + L2，1024 维） | ⚠️ 偏离 | 稀疏那一路用 SQLite FTS5 trigram 顶替 |
| 入库 | Milvus（dense + sparse 双字段） | Milvus 单 dense 字段（IP + AUTOINDEX） | 跟随上一条 | payload 里存了 chunk_id/doc_id，可回查正文 |
| 元数据 | MySQL 存文档、Redis 缓存 | MySQL `documents`/`chunks` + Redis 缓存 | ✅ 一致 | 端口 3307 / 6379 |

## 二、在线检索

| 环节 | 参考模板 | MC_RAG 现状 | 偏离 | 说明 |
|---|---|---|---|---|
| 意图识别 | 微调 BERT 二分类（专业 / 非专业），非专业直接问大模型 | 无 | ⚠️ 缺失 | `bert_query_classifier2` 在本机，但标签是教育领域 |
| 查询策略 | LLM 选 4 种策略：直接 / HyDE / 子查询 / 回溯 | 无，直接用原问题 | ⚠️ 缺失 | 对模糊、多跳问题影响明显 |
| 混合检索 | Milvus 内 dense + sparse 双路召回 | Milvus dense + SQLite FTS5 trigram 双路 | 等价实现 | 用 RRF（k=60）融合，另加标题 / 小节名加分 |
| 粗排 | 取子块 | 取 chunk（`candidates=30`） | ✅ 一致 | |
| 父文档回填 | 子块 → 父块 | 只按 doc_id 去重，不回填父文档 | ⚠️ 缺失 | MySQL 里有全文，技术上很容易补 |
| 精排 | BGE-reranker-large，取 top 3 | 实现了 DashScope gte-rerank + LLM listwise，**默认关闭** | ⚠️ 偏离 | 之前用 DeepSeek listwise 测过，R@1 +3.2pp 但 R@3 −7.8pp；本地 cross-encoder 还没试 |
| 生成 | 大模型 + top3 文档 | DeepSeek-chat + 片段编号引用 + "资料不足就说不足" | ✅ 更严 | `scripts/ask.py` |
| 缓存 | Redis 命中直接返回 | 只缓存检索结果（TTL 600s） | 部分 | |

## 三、FQA 层（`mysql_fqa`）

| 环节 | 参考模板 | MC_RAG 现状 |
|---|---|---|
| 问答库 | MySQL 存咨询问答对 | 无（我们没有 FAQ 语料） |
| Redis 问题缓存 | 问题列表 + jieba 分词结果 | 无 |
| BM25 + softmax + 0.85 阈值 | 高分直接返回缓存答案，低分转 RAG | 无 |
| 兜底 | 脏数据 / 空答案时转 RAG | 无 |

**这一层我们整层缺失**，但它依赖"高频咨询问答对"这种数据源——我们现在的语料是百科/教程，
不是客服问答。要么补一份 FAQ 语料，要么这一层先不做。

## 四、结论

主干没偏：**离线建库（解析 → 切分 → 向量 → Milvus/MySQL）→ 在线混合检索（双路召回 + 融合）
→ 精排 → 大模型生成** 这条链路是一致的，指标也可用（64 条评测：R@1 57.8%、R@10 93.8%）。

偏的是五个"增强件"：

1. 父子块（子块检索、父块喂模型）
2. BGE-M3 稀疏向量（真正的双路混合）
3. 本地 BGE-reranker-large 精排
4. 查询策略（HyDE / 子查询 / 回溯）
5. 意图识别 + FQA 缓存层

## 五、建议补齐顺序

| 优先级 | 事项 | 工作量 | 预期收益 |
|---|---|---|---|
| P0 | 接本地 `bge-reranker-large` 精排并重测 | 0.5 天 | 精排质量通常比 LLM listwise 稳 |
| P0 | 父块回填（命中子块后取所属文档/二级标题整段） | 0.5 天 | 生成答案更完整，减少"只给半句" |
| P1 | BGE-M3 稀疏向量入库，替换 FTS 那一路 | 1–2 天 | 专名（模组名、物品名）召回更稳 |
| P1 | 查询策略（先做 HyDE + 回溯，子查询后置） | 1 天 | 模糊问题、指代问题 |
| P2 | 意图识别（先用 LLM 提示词分类，不上微调 BERT） | 0.5 天 | 闲聊类问题不再走检索 |
| P3 | FQA 层 | 需 FAQ 语料 | — |
