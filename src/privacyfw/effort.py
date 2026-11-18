"""RQ3: how much extra configuration does the firewall require from people?

Measured without a user study, as the proposal says: count the privacy metadata that each
scenario's manifests carry, split by who must write it (operators vs developers), relative
to the size of the manifests.
"""

from __future__ import annotations

import statistics
from typing import Any

import yaml

from .annotations import ANN_DEPENDS_ON, ANN_PURPOSE, ANN_SENSITIVE
from .scenarios import scenario_manifests


def _annotation_values(manifest: dict) -> dict[str, str]:
    """Privacy annotations on the object itself and, for Deployments, on the Pod template."""
    found: dict[str, str] = {}
    meta = manifest.get("metadata") or {}
    template = ((manifest.get("spec") or {}).get("template") or {}).get("metadata") or {}
    for source in (meta.get("annotations") or {}, template.get("annotations") or {}):
        for key in (ANN_SENSITIVE, ANN_PURPOSE, ANN_DEPENDS_ON):
            if key in source:
                found[key] = source[key]
    return found


def scenario_effort(scn: dict) -> dict[str, Any]:
    final: dict[tuple[str, str, str], dict] = {}
    for m in scenario_manifests(scn):
        meta = m.get("metadata") or {}
        final[(m.get("kind", ""), meta.get("namespace", ""), meta.get("name", ""))] = m
    operator_lines = developer_lines = dependency_entries = total_lines = 0
    for m in final.values():
        total_lines += len(yaml.safe_dump(m, sort_keys=False).splitlines())
        ann = _annotation_values(m)
        operator_lines += sum(1 for k in (ANN_SENSITIVE, ANN_PURPOSE) if k in ann)
        if ANN_DEPENDS_ON in ann:
            developer_lines += 1
            dependency_entries += len([p for p in ann[ANN_DEPENDS_ON].split(",") if p.strip()])
    privacy_lines = operator_lines + developer_lines
    return {
        "scenario": scn["name"],
        "resources": len(final),
        "operator_annotation_lines": operator_lines,
        "developer_annotation_lines": developer_lines,
        "dependency_entries": dependency_entries,
        "privacy_lines": privacy_lines,
        "total_manifest_lines": total_lines,
        "overhead_pct": round(100.0 * privacy_lines / total_lines, 2) if total_lines else 0.0,
    }


def summarize_effort(rows: list[dict]) -> dict[str, Any]:
    def stat(key: str) -> dict[str, float]:
        xs = [r[key] for r in rows]
        return {
            "mean": round(statistics.fmean(xs), 2),
            "median": round(statistics.median(xs), 2),
            "max": max(xs),
        }

    return {
        "scenarios": len(rows),
        "operator_annotation_lines": stat("operator_annotation_lines"),
        "developer_annotation_lines": stat("developer_annotation_lines"),
        "dependency_entries": stat("dependency_entries"),
        "privacy_lines": stat("privacy_lines"),
        "overhead_pct": stat("overhead_pct"),
    }
