"""极小的状态图引擎：节点 + 普通边 + 条件边 + trace。

为什么要自己写：整条链路只用标准库，四张图的节点加起来不到二十个，为这点路由引一个
langgraph 不划算（虽然现在 pip 能装了）。这里保留 LangGraph 的三个核心语义，后面真要
换 langgraph 时，``add_node / add_edge / add_conditional`` 的写法可以一一对应迁过去。

    builder = Graph("qa")
    builder.add_node("guard", guard_fn)
    builder.add_conditional("guard", router_fn, {"hit": "answer", "miss": "retrieve"})
    builder.add_edge("retrieve", END)
    state = builder.run({...})
"""

from __future__ import annotations

import time
from typing import Any, Callable

END = "__end__"
START = "__start__"

Router = Callable[[dict], str]
NodeFn = Callable[[dict], dict | None]


class GraphError(RuntimeError):
    pass


class Graph:
    def __init__(self, name: str = "graph", max_steps: int = 16) -> None:
        self.name = name
        self.max_steps = max_steps
        self._nodes: dict[str, NodeFn] = {}
        self._edges: dict[str, str] = {}
        self._conds: dict[str, tuple[Router, dict[str, str]]] = {}
        self._entry: str | None = None

    # ---- 构建 -------------------------------------------------------------
    def add_node(self, name: str, fn: NodeFn) -> "Graph":
        if name in self._nodes:
            raise GraphError(f"节点重复：{name}")
        self._nodes[name] = fn
        return self

    def set_entry(self, name: str) -> "Graph":
        self._entry = name
        return self

    def add_edge(self, src: str, dst: str) -> "Graph":
        self._edges[src] = dst
        return self

    def add_conditional(self, src: str, router: Router, mapping: dict[str, str]) -> "Graph":
        self._conds[src] = (router, mapping)
        return self

    # ---- 运行 -------------------------------------------------------------
    def run(self, state: dict[str, Any]) -> dict[str, Any]:
        if not self._entry:
            raise GraphError(f"图 {self.name} 没有入口节点")
        node = self._entry
        trace: list[dict] = state.setdefault("trace", [])
        steps = 0
        while True:
            if node == END:
                break
            steps += 1
            if steps > self.max_steps:
                raise GraphError(f"图 {self.name} 超过 {self.max_steps} 步，疑似死循环（停在 {node}）")
            fn = self._nodes.get(node)
            if fn is None:
                raise GraphError(f"图 {self.name} 里没有节点：{node}")

            started = time.perf_counter()
            update = fn(state)
            used = round((time.perf_counter() - started) * 1000, 1)
            if update:
                state.update(update)
            trace.append({"node": node, "ms": used})
            state["trace"] = trace

            if node in self._conds:
                router, mapping = self._conds[node]
                key = router(state)
                if key not in mapping:
                    raise GraphError(f"节点 {node} 的路由返回了未映射的 key：{key}")
                node = mapping[key]
            elif node in self._edges:
                node = self._edges[node]
            else:
                break
        return state

    # ---- 自检（单测/命令行用） -------------------------------------------
    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "entry": self._entry,
            "nodes": sorted(self._nodes),
            "edges": dict(self._edges),
            "conditional": {k: sorted(v[1]) for k, v in self._conds.items()},
        }
