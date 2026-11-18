"""Human-readable rejection messages.

RQ3 asks whether rejections explain the source, path, endpoint and mismatch, so every
violation message always carries all four (checked automatically in the evaluation).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Optional

from .models import Code, Issue, Ref, Violation

HINTS = {
    Code.INVALID_SENSITIVE: 'Set the annotation to exactly "true" or "false".',
    Code.MISSING_PURPOSE: "Ask an operator to add a single purpose to the PVC.",
    Code.INVALID_PURPOSE: "Use one purpose token such as `medical`; matching is case-sensitive.",
    Code.MALFORMED_DEPENDENCY: "Use a comma-separated list of namespace/service names.",
    Code.MISPLACED_DEPENDENCY: "Put depends-on under spec.template.metadata.annotations.",
    Code.UNRESOLVED_SERVICE: "Create the referenced Service first (it may select no Pods yet).",
    Code.UNRESOLVED_PVC: "Create the referenced PVC first.",
    Code.CROSS_NAMESPACE: "Keep dependencies inside the workload's namespace.",
    Code.UNAUTHORIZED_METADATA: "Only members of the configured operator group may change "
    "sensitivity or purpose annotations; ask an operator.",
    Code.GENERATED_POD_MISMATCH: "Generated Pods must carry the Deployment template's "
    "depends-on annotation unchanged.",
    Code.MALFORMED_OBJECT: "Fix the object's metadata.",
    Code.INTERNAL_ERROR: "The webhook could not analyze this request and fails closed; retry.",
}


def describe(ref: Ref) -> str:
    return f"{ref.kind} {ref.namespace}/{ref.name}"


def _q(purpose: Optional[str]) -> str:
    return "<none>" if purpose is None else f'"{purpose}"'


def format_violation(v: Violation) -> str:
    lines = [
        f"{v.code}: sensitive data can reach a public Service declared for a different purpose.",
        f"  source:   {describe(v.source)} (purpose {_q(v.source_purpose)})",
        f"  endpoint: {describe(v.endpoint)} (type {v.endpoint_type}, "
        f"purpose {_q(v.endpoint_purpose)})",
        "  path:",
        f"    {describe(v.path[0])}",
    ]
    for label, node in zip(v.edge_labels, v.path[1:], strict=True):
        lines.append(f"      --[{label}]--> {describe(node)}")
    if v.endpoint_purpose is None:
        lines.append(
            f"  mismatch: the endpoint declares no purpose, source requires {_q(v.source_purpose)}"
        )
    else:
        lines.append(f"  mismatch: {_q(v.source_purpose)} != {_q(v.endpoint_purpose)}")
    lines.append(
        "  fix:      remove the dependency/selector that creates this path, or ask an "
        f"operator to approve purpose {_q(v.source_purpose)} on {describe(v.endpoint)}."
    )
    return "\n".join(lines)


def format_issue(issue: Issue) -> str:
    text = f"{issue.code}: {describe(issue.ref)}: {issue.message}"
    hint = HINTS.get(issue.code)
    return f"{text}\n  fix: {hint}" if hint else text


def format_decision_message(issues: Iterable[Issue], violations: Iterable[Violation]) -> str:
    blocks = [format_issue(i) for i in issues] + [format_violation(v) for v in violations]
    if not blocks:
        return ""
    header = f"Denied by the Privacy Policy Firewall ({len(blocks)} problem(s)):"
    return header + "\n\n" + "\n\n".join(blocks)


def first_line(text: str, limit: int = 220) -> str:
    line = text.splitlines()[0] if text else ""
    return line if len(line) <= limit else line[: limit - 1] + "…"
