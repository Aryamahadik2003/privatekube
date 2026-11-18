"""Annotation vocabulary and strict parsing.

Design rule: be strict and fail closed. A malformed annotation is reported as a problem
(and the resource is rejected) instead of being silently ignored, because silently
ignoring metadata could hide a data flow.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Optional

from .models import Code

DOMAIN = "privacy.example.org"
ANN_SENSITIVE = f"{DOMAIN}/sensitive"
ANN_PURPOSE = f"{DOMAIN}/purpose"
ANN_DEPENDS_ON = f"{DOMAIN}/depends-on"

# Only operators may add/change/remove these (proposal section 4).
GUARDED_KEYS = (ANN_SENSITIVE, ANN_PURPOSE)

# A purpose is one token: 1-63 chars, alphanumeric at both ends. Matching is exact and
# case-sensitive, so "Medical" != "medical".
PURPOSE_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,61}[A-Za-z0-9])?$")
# DNS-1123 label for namespace / service names.
NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")


@dataclass(frozen=True)
class Problem:
    code: str
    message: str


def parse_sensitive(annotations: Mapping[str, str]) -> tuple[bool, list[Problem]]:
    raw = annotations.get(ANN_SENSITIVE)
    if raw is None or raw == "false":
        return False, []
    if raw == "true":
        return True, []
    return False, [
        Problem(
            Code.INVALID_SENSITIVE,
            f'{ANN_SENSITIVE} must be exactly "true" or "false" (got {raw!r}); '
            "quote the value in YAML",
        )
    ]


def parse_purpose(raw: Optional[str]) -> tuple[Optional[str], list[Problem]]:
    """Validate a purpose value. Returns (purpose or None, problems)."""
    if raw is None:
        return None, []
    if raw == "":
        return None, [Problem(Code.INVALID_PURPOSE, f"{ANN_PURPOSE} must not be empty")]
    if "," in raw:
        return None, [
            Problem(
                Code.INVALID_PURPOSE,
                f"{ANN_PURPOSE} must name exactly one purpose, got a list: {raw!r}",
            )
        ]
    if not PURPOSE_RE.match(raw):
        return None, [
            Problem(
                Code.INVALID_PURPOSE,
                f"{ANN_PURPOSE} value {raw!r} is not a valid purpose token "
                "(1-63 chars of [A-Za-z0-9._-], alphanumeric at both ends; "
                "matching is exact and case-sensitive)",
            )
        ]
    return raw, []


def parse_depends_on(
    raw: Optional[str], default_namespace: str
) -> tuple[list[tuple[str, str]], list[Problem]]:
    """Parse ``privacy.example.org/depends-on``.

    Accepts a comma-separated list of ``namespace/service`` entries. A bare ``service`` is
    shorthand for the workload's own namespace. Returns ((namespace, service) pairs,
    problems). A fully empty value declares no dependencies.
    """
    if raw is None or raw.strip() == "":
        return [], []
    deps: list[tuple[str, str]] = []
    problems: list[Problem] = []
    seen: set[tuple[str, str]] = set()
    for part in raw.split(","):
        entry = part.strip()
        if not entry:
            problems.append(
                Problem(
                    Code.MALFORMED_DEPENDENCY,
                    f"{ANN_DEPENDS_ON} has an empty entry in {raw!r}; "
                    'use a list like "ns/service,ns/other"',
                )
            )
            continue
        pieces = entry.split("/")
        if len(pieces) == 1:
            ns, name = default_namespace, pieces[0]
        elif len(pieces) == 2:
            ns, name = pieces
        else:
            problems.append(
                Problem(
                    Code.MALFORMED_DEPENDENCY,
                    f"{ANN_DEPENDS_ON} entry {entry!r} must look like namespace/service",
                )
            )
            continue
        if not NAME_RE.match(ns) or not NAME_RE.match(name):
            problems.append(
                Problem(
                    Code.MALFORMED_DEPENDENCY,
                    f"{ANN_DEPENDS_ON} entry {entry!r} is not a valid "
                    "namespace/service name (DNS-1123 labels)",
                )
            )
            continue
        if (ns, name) not in seen:
            seen.add((ns, name))
            deps.append((ns, name))
    return deps, problems
