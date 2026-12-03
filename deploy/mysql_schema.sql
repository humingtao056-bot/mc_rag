-- MC_RAG 元数据表（MySQL 5.7+/8.0）
--
-- 定位：Milvus 只存向量 + 轻量元数据（chunk_id / doc_id / doc_type / title /
-- heading_text / url / char_count）。正文放这里，检索命中后按 chunk_id 回查即可。
-- 这样向量库存的东西小、重建索引也便宜。
--
-- 预切分命令（docker compose 首次启动会自动执行本文件建库建表）：
--   mysql -h127.0.0.1 -P3307 -uroot -p123456 mc_rag < deploy/mysql_schema.sql

CREATE DATABASE IF NOT EXISTS mc_rag
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

USE mc_rag;

-- 原始文档（data/dataset.jsonl 一行一条）
CREATE TABLE IF NOT EXISTS documents (
  doc_id       VARCHAR(191) NOT NULL COMMENT 'mcwiki:红石中继器 / mcmod:class:2 / modrinth:shader:xxx',
  site         VARCHAR(64)  NOT NULL DEFAULT '',
  lang         VARCHAR(16)  NOT NULL DEFAULT 'zh',
  doc_type     VARCHAR(32)  NOT NULL DEFAULT '' COMMENT 'wiki/mod/tutorial/modpack/shader/resourcepack',
  title        VARCHAR(255) NOT NULL DEFAULT '',
  url          VARCHAR(1024) NOT NULL DEFAULT '',
  revision_id  VARCHAR(64)  NULL,
  article_id   VARCHAR(64)  NULL,
  categories   TEXT         NULL COMMENT 'JSON 数组',
  headings     MEDIUMTEXT   NULL COMMENT 'JSON 数组',
  text         LONGTEXT     NOT NULL COMMENT '清洗后正文',
  char_count   INT          NOT NULL DEFAULT 0,
  table_count  INT          NOT NULL DEFAULT 0,
  fetched_at   VARCHAR(40)  NOT NULL DEFAULT '',
  content_sha256 CHAR(64)   NOT NULL DEFAULT '',
  PRIMARY KEY (doc_id),
  KEY idx_doc_type (doc_type),
  KEY idx_sha (content_sha256)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 切分后的块（data/chunks.jsonl 一行一条；Qdrant 的 payload 与这里对齐）
CREATE TABLE IF NOT EXISTS chunks (
  chunk_id     VARCHAR(191) NOT NULL COMMENT 'doc_id::0007',
  doc_id       VARCHAR(191) NOT NULL,
  doc_type     VARCHAR(32)  NOT NULL DEFAULT '',
  title        VARCHAR(255) NOT NULL DEFAULT '',
  heading_path VARCHAR(4096) NOT NULL DEFAULT '' COMMENT '用 / 连接',
  heading_text VARCHAR(1024) NOT NULL DEFAULT '',
  chunk_index  INT          NOT NULL DEFAULT 0,
  char_count   INT          NOT NULL DEFAULT 0,
  url          VARCHAR(1024) NOT NULL DEFAULT '',
  text         MEDIUMTEXT   NOT NULL,
  PRIMARY KEY (chunk_id),
  KEY idx_doc (doc_id),
  KEY idx_type (doc_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 嵌入进度（scripts/embed_chunks.py 的 embed_state.json 落库版，可选）
CREATE TABLE IF NOT EXISTS embed_jobs (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  model       VARCHAR(64)  NOT NULL,
  rows_done   INT          NOT NULL DEFAULT 0,
  rows_total  INT          NOT NULL DEFAULT 0,
  dim         INT          NOT NULL DEFAULT 0,
  updated_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 评测问题集（data/eval_queries.jsonl）
CREATE TABLE IF NOT EXISTS eval_queries (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  query            TEXT         NOT NULL,
  expected_doc_id  VARCHAR(191) NOT NULL,
  note             VARCHAR(255) NULL,
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
