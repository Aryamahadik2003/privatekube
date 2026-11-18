"""Graph export (Mermaid / Graphviz DOT) for demos and debugging."""

from __future__ import annotations

import re
from collections.abc import Iterable

from .graph import Graph
from .models import PVCResource, Ref, ServiceResource, Violation


def _id(ref: Ref) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", f"{ref.kind}_{ref.namespace}_{ref.name}")


def _label(graph: Graph, ref: Ref) -> str:
    node = graph.resources[ref]
    extra = ""
    if isinstance(node, PVCResource) and node.sensitive:
        extra = f"\\nsensitive: {node.purpose}"
    elif isinstance(node, ServiceResource):
        extra = f"\\n{node.service_type}" + (f" purpose: {node.purpose}" if node.purpose else "")
    return f"{ref.kind} {ref.namespace}/{ref.name}{extra}"


def _edges(graph: Graph) -> list[tuple[Ref, Ref, bool]]:
    """Merge a<->b edge pairs into one bidirectional edge."""
    seen: set[tuple[Ref, Ref]] = set()
    out: list[tuple[Ref, Ref, bool]] = []
    for a, nbrs in graph.adj.items():
        for b in nbrs:
            if (a, b) in seen:
                continue
            both = a in graph.adj.get(b, {})
            seen.add((a, b))
            if both:
                seen.add((b, a))
            out.append((a, b, both))
    return out


def _bad_nodes(violations: Iterable[Violation]) -> set[Ref]:
    return {n for v in violations for n in v.path}


def to_mermaid(graph: Graph, violations: Iterable[Violation] = ()) -> str:
    bad = _bad_nodes(violations)
    lines = ["graph LR"]
    for ref in sorted(graph.resources):
        node = graph.resources[ref]
        label = _label(graph, ref).replace("\\n", "<br/>")
        cls = ""
        if isinstance(node, PVCResource) and node.sensitive:
            cls = ":::source"
        elif isinstance(node, ServiceResource) and node.is_public:
            cls = ":::public"
        if ref in bad:
            cls = ":::violation"
        lines.append(f'  {_id(ref)}["{label}"]{cls}')
    for a, b, both in _edges(graph):
        lines.append(f"  {_id(a)} {'<-->' if both else '-->'} {_id(b)}")
    lines += [
        "  classDef source fill:#fde68a,stroke:#b45309",
        "  classDef public fill:#bfdbfe,stroke:#1d4ed8",
        "  classDef violation fill:#fecaca,stroke:#b91c1c,stroke-width:2px",
    ]
    return "\n".join(lines)


def to_dot(graph: Graph, violations: Iterable[Violation] = ()) -> str:
    bad = _bad_nodes(violations)
    lines = ["digraph pfw {", "  rankdir=LR;", "  node [shape=box, fontname=Helvetica];"]
    for ref in sorted(graph.resources):
        node = graph.resources[ref]
        color = "black"
        if isinstance(node, PVCResource) and node.sensitive:
            color = "darkorange"
        elif isinstance(node, ServiceResource) and node.is_public:
            color = "blue"
        if ref in bad:
            color = "red"
        lines.append(f'  {_id(ref)} [label="{_label(graph, ref)}", color={color}];')
    for a, b, both in _edges(graph):
        attr = " [dir=both]" if both else ""
        lines.append(f"  {_id(a)} -> {_id(b)}{attr};")
    lines.append("}")
    return "\n".join(lines)
