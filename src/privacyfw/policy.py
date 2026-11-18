"""Policy evaluation: for every sensitive source d and every public endpoint p reachable
from d, require pi(d) == pi(p) (exact, case-sensitive).

Breadth-first search from each sensitive PVC, visited-set for cycles, so traversal is
O(s * (|V| + |E|)) for s sensitive sources (proposal section 3). BFS yields a shortest
path, which is what we show in rejection messages.
"""

from __future__ import annotations

from collections import deque
from typing import Optional

from .graph import Graph
from .models import Ref, ServiceResource, Violation


def find_violations(graph: Graph, *, max_depth: Optional[int] = None) -> list[Violation]:
    """Return one Violation per (source, public endpoint) pair whose purposes differ.

    ``max_depth`` limits path length in edges (used by the baseline analyzer, which only
    looks at PVC -> workload -> Service).
    """
    violations: list[Violation] = []
    for src in graph.sensitive_sources():
        parent: dict[Ref, Optional[tuple[Ref, str]]] = {src.ref: None}
        depth: dict[Ref, int] = {src.ref: 0}
        queue: deque[Ref] = deque([src.ref])
        while queue:
            cur = queue.popleft()
            if max_depth is not None and depth[cur] >= max_depth:
                continue
            for nxt, label in graph.adj.get(cur, {}).items():
                if nxt in parent:
                    continue
                parent[nxt] = (cur, label)
                depth[nxt] = depth[cur] + 1
                queue.append(nxt)

        for ref in sorted(parent):
            node = graph.resources.get(ref)
            if not isinstance(node, ServiceResource) or not node.is_public:
                continue
            # A source without a valid purpose can match nothing (fail closed).
            if src.purpose is not None and node.purpose == src.purpose:
                continue
            nodes: list[Ref] = [ref]
            labels: list[str] = []
            step = parent[ref]
            while step is not None:
                prev, label = step
                nodes.append(prev)
                labels.append(label)
                step = parent[prev]
            nodes.reverse()
            labels.reverse()
            violations.append(
                Violation(
                    source=src.ref,
                    endpoint=ref,
                    source_purpose=src.purpose,
                    endpoint_purpose=node.purpose,
                    endpoint_type=node.service_type,
                    path=tuple(nodes),
                    edge_labels=tuple(labels),
                )
            )
    violations.sort(key=lambda v: v.key)
    return violations
