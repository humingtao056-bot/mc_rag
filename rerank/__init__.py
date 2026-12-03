"""重排（rerank）适配层：把"召回"和"排序"分开。

召回阶段（向量 + 词法 RRF）追求"答案块别丢"，用 ``top-N`` 换召回；
重排阶段（cross-encoder 类模型）逐条读 ``(问题, 片段)``，把真正回答问题的那块顶上来，
用来修 R@1 —— 实测这比继续调融合权重有效得多。

本层只做协议适配，不做本地推理：模型跑在 DashScope 上（``gte-rerank-v2``），
本机依旧只用标准库发 HTTP。
"""

from rerank.client import DashScopeReranker, LLMReranker, RerankError  # noqa: F401

__all__ = ["DashScopeReranker", "LLMReranker", "RerankError"]
