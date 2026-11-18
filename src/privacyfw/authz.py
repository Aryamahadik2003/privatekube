"""Operator-only metadata guard (proposal section 4).

Only an administrator-configured operator group may create or change sensitivity and
purposes. The webhook compares old and new annotations, including removals, so a developer
cannot launder a flow by dropping ``sensitive`` or by forging a matching ``purpose`` on a
public Service.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Optional

from .annotations import GUARDED_KEYS
from .models import PVC, SERVICE, Code, Issue, Ref

GUARDED_KINDS = (PVC, SERVICE)


def annotations_of(obj: Optional[Mapping[str, Any]]) -> dict[str, str]:
    meta = (obj or {}).get("metadata")
    ann = meta.get("annotations") if isinstance(meta, dict) else None
    if not isinstance(ann, dict):
        return {}
    return {str(k): (v if isinstance(v, str) else str(v)) for k, v in ann.items()}


def is_operator(
    user_info: Optional[Mapping[str, Any]],
    operator_groups: Iterable[str],
    operator_users: Iterable[str] = (),
) -> bool:
    info = user_info or {}
    groups = info.get("groups") or []
    if set(groups) & set(operator_groups):
        return True
    return info.get("username") in set(operator_users)


def check_metadata_change(
    ref: Ref,
    new_obj: Optional[Mapping[str, Any]],
    old_obj: Optional[Mapping[str, Any]],
    user_info: Optional[Mapping[str, Any]],
    operator_groups: Iterable[str],
    operator_users: Iterable[str] = (),
) -> list[Issue]:
    """Return an Issue if a non-operator adds/changes/removes a guarded annotation."""
    if ref.kind not in GUARDED_KINDS:
        return []
    new_ann = annotations_of(new_obj)
    old_ann = annotations_of(old_obj)
    changes: list[str] = []
    for key in GUARDED_KEYS:
        before, after = old_ann.get(key), new_ann.get(key)
        if before == after:
            continue
        if before is None:
            changes.append(f"added {key}={after!r}")
        elif after is None:
            changes.append(f"removed {key} (was {before!r})")
        else:
            changes.append(f"changed {key} from {before!r} to {after!r}")
    if not changes or is_operator(user_info, operator_groups, operator_users):
        return []
    who = (user_info or {}).get("username", "<unknown>")
    return [
        Issue(
            Code.UNAUTHORIZED_METADATA,
            ref,
            f"user {who!r} is not an operator but {'; '.join(changes)}",
        )
    ]
