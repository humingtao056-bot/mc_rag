# 向量库选型（2026-11-08）

**当前状态**：嵌入模型已定为阿里百炼 `text-embedding-v4`（1024 维，OpenAI 兼容模式）；
向量库尚未确定（用户 2026-11-08 选择"先别定"）。切分已完成，`scripts/embed_chunks.py`
与 `scripts/search_local.py` 已用 mock 服务验证过整条链路，等 key 即可跑真向量。

## 数据规模

| 项目 | 数值 |
| --- | --- |
| chunk 数 | 74,676 |
| 正文总字数 | 4,055.8 万 |
| 平均 chunk | 543 字（P50 458，P90 979，最大 1250） |
| 向量体积（1024 维 float32） | 306 MB |
| 向量体积（1024 维 float16） | 153 MB |
| 向量体积（1024 维 int8 量化） | 77 MB |
| 原文体积（chunks.jsonl） | 116 MB |

结论：这是**小规模**语料。任何一款向量库都能装下，选型重点不是"能不能扛"，
而是"小主机上部署是否省心、过滤和混合检索是否够用"。

## 候选方案

| 方案 | 部署 | 内存 | 过滤 | 混合检索 | 评价 |
| --- | --- | --- | --- | --- | --- |
| Qdrant | 单容器，`docker run` 一行 | 200–400 MB | payload filter，表达式丰富 | 原生 sparse 向量（可配 BM25） | 轻量好用，适配层已写好（`store/qdrant.py`），但因已定 Milvus 不启用 |
| Milvus | 3 容器起（etcd + minio + milvus） | 2 GB+ | 支持（`doc_type == "wiki"`） | 支持 sparse，官方 hybrid_search | **已选定**：对齐 edu_rag 的生产栈，`store/milvus.py` 走 REST、无需 pymilvus |
| Redis Stack / Redis 8 | 单容器 | 100–300 MB | 支持（tag/numeric） | RediSearch 全文 + 向量 | 你的 Redis 是普通版、没有 RediSearch 模块；本项目中 Redis 只做检索缓存 |
| MySQL 8 | 已有 | 低 | SQL | 无 | 没有向量索引，7.5 万 × 1024 维暴力扫描在纯 Python 里约 30–60 秒/次，不可用 |
| pgvector | 单容器 | 200 MB | SQL | 支持 tsvector | 也可以，但要额外维护一套 PG；你现有栈里没有 PG |

## 推荐架构

```
本机（现在）：chunk_dataset.py → embed_chunks.py → vectors.f32 + ids.jsonl
                    ↓（一次性导入，HTTP REST）
小主机（docker compose）：Milvus 2.5 standalone（collection: mc_chunks, 1024 维, IP）
        + MySQL 3307（documents 19172 行 / chunks 74676 行，正文在这里）
        + Redis 6379（检索结果缓存、热词）
```

关键点：

1. **Milvus 只存轻量字段**（`chunk_id / doc_id / doc_type / title / heading_text / url / char_count`），
   正文留在 MySQL，命中后按 `chunk_id` 回查——集合小、加载快、重建便宜。
2. **指标用 IP**（edu_rag 的约定，`IVF_FLAT/ IP`）；我们的向量已 L2 归一化，IP 等价于余弦。
3. **过滤**：检索时带 `doc_type == "wiki"` 这类表达式，避免"问光影却召回红石教程"。
4. **混合检索**：第一版只做 dense；FTS5 trigram 已可作词法路（Recall@10 43.8%），
   后续用 RRF 融合 dense + 词法两路结果。

## 嵌入模型

需要 OpenAI 兼容的 `/embeddings` 接口（本机装不了 `sentence-transformers`，也没有 GPU）。

| 服务 | 模型 | 维度 | 备注 |
| --- | --- | --- | --- |
| 阿里百炼 DashScope | `text-embedding-v4` | 1024（可调 512/768） | 中文效果好，按 token 计费，兼容模式 base_url `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 硅基流动 SiliconFlow | `BAAI/bge-m3` | 1024 | 便宜，中英混排稳，base_url `https://api.siliconflow.cn/v1` |
| 智谱 | `embedding-3` | 2048/1024/512 | 可指定维度 |
| 本地 Ollama | `bge-m3` / `nomic-embed-text` | 1024 / 768 | 免费，但小主机 CPU 上 7.5 万块约 2–4 小时 |

成本估算：4,055.8 万字 ≈ 2,700 万 tokens（中文约 1.5 字/token），
按 bge-m3 约 ¥0.5/百万 tokens 计，**一次性约 15 元**。

## 本机限制（重要）

- `pip install` 全部失败：`[Errno 13] Permission denied: ...pip-unpack-...\numpy-...whl`，
  结论是本机只能用标准库，向量以 `array('f').tofile()` 写 float32 二进制。
- 因此流水线只在"调 API 拿向量"这一步联网，其余全离线；导入 Qdrant 用 HTTP REST（urllib）即可。
