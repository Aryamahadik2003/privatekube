"""Whole-state audit: "Existing resources will be audited before enforcement"."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from .graph import Graph, build_graph
from .models import Issue, Resource, Violation
from .normalize import normalize
from .policy import find_violations


@dataclass
class AuditReport:
    graphs: dict[str, Graph] = field(default_factory=dict)
    violations: list[Violation] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.violations and not self.issues


def audit_objects(objects: Iterable[dict], *, include_dependencies: bool = True) -> AuditReport:
    """Build one graph per namespace from raw objects and report every violation/issue."""
    by_ns: dict[str, list[Resource]] = defaultdict(list)
    for obj in objects:
        res = normalize(obj)
        if res is not None:
            by_ns[res.ref.namespace].append(res)
    report = AuditReport()
    for ns in sorted(by_ns):
        graph = build_graph(by_ns[ns], include_dependencies=include_dependencies)
        report.graphs[ns] = graph
        report.violations.extend(find_violations(graph))
        report.issues.extend(graph.issues)
    return report
