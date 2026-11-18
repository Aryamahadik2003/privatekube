"""Shared test helpers."""

from __future__ import annotations

import copy
from collections.abc import Iterable

from privacyfw import builders as b
from privacyfw.admission import AdmissionController, Decision
from privacyfw.normalize import normalize
from privacyfw.state import InMemoryClusterState, object_key


def res(*objs: dict):
    """Normalize manifests (builders output) into Resources."""
    return [normalize(o) for o in objs]


def submit(
    controller: AdmissionController, obj: dict, actor: str = "operator"
) -> Decision:
    """Send one object through admission; apply it to the controller's state if allowed."""
    state = controller.state
    assert isinstance(state, InMemoryClusterState)
    kind, ns, name = object_key(obj)
    old = state.get(kind, ns, name)
    review = b.admission_review(
        "UPDATE" if old else "CREATE", obj, old=copy.deepcopy(old), actor=actor
    )
    decision = controller.decide(review["request"])
    if not decision.blocking:
        state.apply(obj)
    return decision


def apply_all(controller: AdmissionController, objs: Iterable[dict], actor: str = "operator"):
    for obj in objs:
        d = submit(controller, obj, actor)
        assert not d.blocking, d.message
