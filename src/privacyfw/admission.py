"""AdmissionReview handling: the decision pipeline of the webhook.

Pipeline for a CREATE/UPDATE of a supported kind in an enforced namespace:

 1. Operator guard: non-operators may not add/change/remove sensitivity or purpose.
 2. Normalize + validate the incoming object's own metadata.        (reject early, no API read)
 3. Read the namespace's current objects (PVCs, Pods, Services, Deployments).
 4. Generated-Pod check: Pods spawned by a Deployment must carry its template's depends-on.
 5. Build the graph for (cluster state + proposed object) and search for violations.
 6. Reject if the request's own references are unresolved, or if it *introduces* a violation
    that the current cluster state does not already have (pre-existing violations are the
    audit's job and must not block unrelated changes, e.g. scaling a Deployment).

Anything unexpected fails closed (deny), as the proposal requires.
"""

from __future__ import annotations

import copy
import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional

from . import authz
from .explain import first_line, format_decision_message
from .graph import build_graph, generated_owner
from .models import (
    DEPLOYMENT,
    PVC,
    SERVICE,
    Code,
    Issue,
    Ref,
    Violation,
    Workload,
)
from .normalize import normalize
from .policy import find_violations
from .state import ClusterState

log = logging.getLogger("privacyfw.admission")

SUPPORTED_GVK = frozenset(
    {("", PVC), ("", "Pod"), ("", SERVICE), ("apps", DEPLOYMENT)}
)
DEFAULT_EXEMPT_NAMESPACES = ("kube-system", "kube-public", "kube-node-lease", "privacy-firewall")
BASELINE_MAX_DEPTH = 2  # PVC -> workload -> Service


@dataclass(frozen=True)
class Config:
    operator_groups: tuple[str, ...] = ("privacy-operators",)
    operator_users: tuple[str, ...] = ()
    exempt_namespaces: tuple[str, ...] = DEFAULT_EXEMPT_NAMESPACES
    mode: str = "enforce"  # "enforce" rejects; "audit" only warns (safe roll-out)
    analyzer: str = "full"  # "full" graph search; "baseline" = mounts+selectors only
    # Opt-in mitigation of the documented concurrency limitation (proposal section 4): evaluate
    # requests of one namespace one at a time and remember what was just admitted for a few
    # seconds, so a concurrent request sees it even before the API server has persisted it.
    # Single webhook replica only; failures can only add (never remove) denials.
    serialize: bool = False
    pending_ttl_s: float = 10.0

    def __post_init__(self) -> None:
        if self.mode not in ("enforce", "audit"):
            raise ValueError(f"mode must be 'enforce' or 'audit', got {self.mode!r}")
        if self.analyzer not in ("full", "baseline"):
            raise ValueError(f"analyzer must be 'full' or 'baseline', got {self.analyzer!r}")


@dataclass
class Decision:
    allowed: bool
    would_deny: bool = False  # audit mode: policy says deny, request still allowed
    issues: list[Issue] = field(default_factory=list)
    violations: list[Violation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    note: str = ""
    preexisting: int = 0
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def blocking(self) -> bool:
        """What the policy decided, independent of enforce/audit mode."""
        return self.would_deny or not self.allowed

    @property
    def message(self) -> str:
        return format_decision_message(self.issues, self.violations) if self.blocking else ""

    @property
    def codes(self) -> list[str]:
        return [i.code for i in self.issues] + [v.code for v in self.violations]


class Stats:
    """Tiny thread-safe counters + recent latency window (exposed on /stats)."""

    def __init__(self, window: int = 1000) -> None:
        self._lock = threading.Lock()
        self.counts = {"allowed": 0, "denied": 0, "skipped": 0, "errors": 0, "audit_would_deny": 0}
        self._recent: deque[float] = deque(maxlen=window)

    def record(self, d: Decision) -> None:
        with self._lock:
            if d.note.startswith("skipped"):
                self.counts["skipped"] += 1
            elif d.allowed:
                self.counts["allowed"] += 1
            else:
                self.counts["denied"] += 1
            if d.would_deny:
                self.counts["audit_would_deny"] += 1
            if any(i.code == Code.INTERNAL_ERROR for i in d.issues):
                self.counts["errors"] += 1
            if "total_ms" in d.timings:
                self._recent.append(d.timings["total_ms"])

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            xs = sorted(self._recent)
            counts = dict(self.counts)

        def pct(p: float) -> Optional[float]:
            if not xs:
                return None
            rank = math.ceil(p * len(xs))  # nearest-rank percentile
            return round(xs[min(len(xs), max(1, rank)) - 1], 3)

        return {"counts": counts, "window": len(xs), "p50_ms": pct(0.50), "p95_ms": pct(0.95)}


class AdmissionController:
    def __init__(
        self,
        state: ClusterState,
        config: Optional[Config] = None,
        stats: Optional[Stats] = None,
        log_decisions: bool = False,
    ) -> None:
        self.state = state
        self.config = config or Config()
        self.stats = stats or Stats()
        self.log_decisions = log_decisions
        self._clock = time.monotonic  # replaceable in tests
        self._ns_locks: dict[str, threading.Lock] = {}
        self._ns_locks_guard = threading.Lock()
        # namespace -> {(kind, name): (expires_at, object)} of recently admitted writes
        self._pending: dict[str, dict[tuple[str, str], tuple[float, dict]]] = {}

    # ------------------------------------------------------------------ public API

    def review(self, review: dict) -> dict:
        """AdmissionReview (v1) in -> AdmissionReview out. Raises ValueError only when the
        payload is not an AdmissionReview at all (the server answers 400)."""
        if not isinstance(review, dict) or not isinstance(review.get("request"), dict):
            raise ValueError("payload is not an AdmissionReview with a request")
        req = review["request"]
        try:
            decision = self.decide(req)
        except Exception as exc:  # fail closed
            log.exception("policy analysis failed")
            decision = Decision(
                allowed=False,
                issues=[
                    Issue(
                        Code.INTERNAL_ERROR,
                        _request_ref(req),
                        f"policy analysis failed ({type(exc).__name__}: {exc}); failing closed",
                    )
                ],
            )
            self.stats.record(decision)
        if self.log_decisions:
            _log_decision(req, decision)
        return _response(review, req.get("uid", ""), decision)

    def decide(self, req: dict) -> Decision:
        if not self.config.serialize:
            return self._decide(req)
        obj = req.get("object") if isinstance(req.get("object"), dict) else {}
        meta = obj.get("metadata") or {}
        namespace = req.get("namespace") or meta.get("namespace") or "default"
        with self._namespace_lock(namespace):
            decision = self._decide(req)
            if (decision.allowed and not req.get("dryRun") and obj
                    and not decision.note.startswith("skipped")):
                self._remember(namespace, req, obj)
            return decision

    def _namespace_lock(self, namespace: str) -> Any:
        with self._ns_locks_guard:
            return self._ns_locks.setdefault(namespace, threading.Lock())

    def _remember(self, namespace: str, req: dict, obj: dict) -> None:
        name = (obj.get("metadata") or {}).get("name") or req.get("name")
        kind = obj.get("kind") or (req.get("kind") or {}).get("kind")
        if not name or not kind:
            return  # generateName objects: nothing stable to remember
        stored = copy.deepcopy(obj)
        stored.setdefault("kind", kind)
        stored.setdefault("apiVersion", _api_version(req.get("kind") or {}))
        stored.setdefault("metadata", {}).setdefault("namespace", namespace)
        now = self._clock()
        bucket = self._pending.setdefault(namespace, {})
        for key in [k for k, (exp, _) in bucket.items() if exp <= now]:
            del bucket[key]
        bucket[(kind, name)] = (now + self.config.pending_ttl_s, stored)

    def _read_namespace(self, namespace: str) -> list[dict]:
        raw = self.state.list_namespace(namespace)
        if not self.config.serialize:
            return raw
        now = self._clock()
        overlay = {k: o for k, (exp, o) in self._pending.get(namespace, {}).items() if exp > now}
        if not overlay:
            return raw
        kept = [o for o in raw if (o.get("kind"), (o.get("metadata") or {}).get("name"))
                not in overlay]
        return kept + list(overlay.values())

    def _decide(self, req: dict) -> Decision:
        t0 = time.perf_counter()
        gvk = req.get("kind") or {}
        if (gvk.get("group") or "", gvk.get("kind")) not in SUPPORTED_GVK:
            return self._finish(Decision(True, note="skipped: kind not enforced"), t0)
        if req.get("subResource"):
            return self._finish(Decision(True, note="skipped: subresource"), t0)
        if req.get("operation") not in ("CREATE", "UPDATE"):
            return self._finish(Decision(True, note="skipped: operation not enforced"), t0)

        obj = req.get("object")
        meta = obj.get("metadata") if isinstance(obj, dict) else None
        if not isinstance(obj, dict):
            ref = _request_ref(req)
            issue = Issue(Code.MALFORMED_OBJECT, ref, "request carries no object")
            return self._finish(Decision(False, issues=[issue]), t0)
        namespace = req.get("namespace") or (meta or {}).get("namespace") or "default"
        if namespace in self.config.exempt_namespaces:
            return self._finish(Decision(True, note="skipped: exempt namespace"), t0)

        resource = normalize(obj, namespace, req.get("name"))
        if resource is None:  # unreachable: GVK already checked
            return self._finish(Decision(True, note="skipped: kind not modelled"), t0)

        old = req.get("oldObject") if isinstance(req.get("oldObject"), dict) else None
        issues = authz.check_metadata_change(
            resource.ref,
            obj,
            old,
            req.get("userInfo"),
            self.config.operator_groups,
            self.config.operator_users,
        )
        issues += resource.issues
        warnings = list(resource.warnings)
        if issues:  # reject without touching the API server
            return self._finish(Decision(False, issues=issues, warnings=warnings), t0)

        t_api = time.perf_counter()
        raw = self._read_namespace(namespace)
        api_ms = (time.perf_counter() - t_api) * 1000.0

        t_an = time.perf_counter()
        existing = [r for r in (normalize(o, namespace) for o in raw) if r is not None]
        use_deps = self.config.analyzer != "baseline"
        max_depth = None if use_deps else BASELINE_MAX_DEPTH

        if use_deps and isinstance(resource, Workload) and resource.ref.kind == "Pod":
            issues += self._generated_pod_issues(resource, existing)

        candidate = [r for r in existing if r.ref != resource.ref] + [resource]
        graph = build_graph(candidate, include_dependencies=use_deps)
        issues += [i for i in graph.issues if i.ref == resource.ref]

        violations = find_violations(graph, max_depth=max_depth)
        preexisting = 0
        if violations:
            base_graph = build_graph(existing, include_dependencies=use_deps)
            base_keys = {v.key for v in find_violations(base_graph, max_depth=max_depth)}
            new = [v for v in violations if v.key not in base_keys]
            preexisting = len(violations) - len(new)
            violations = new
        analysis_ms = (time.perf_counter() - t_an) * 1000.0

        if preexisting:
            warnings.append(
                f"{preexisting} pre-existing privacy violation(s) in namespace "
                f"'{namespace}' were not introduced by this change; run `pfw audit`."
            )
        decision = Decision(
            allowed=not (issues or violations),
            issues=issues,
            violations=violations,
            warnings=warnings,
            preexisting=preexisting,
        )
        decision.timings["api_read_ms"] = api_ms
        decision.timings["analysis_ms"] = analysis_ms
        return self._finish(decision, t0)

    # ------------------------------------------------------------------ internals

    def _generated_pod_issues(self, pod: Workload, existing: list) -> list[Issue]:
        deployments = {r.ref: r for r in existing if r.ref.kind == DEPLOYMENT}
        owner_ref = generated_owner(pod, set(deployments))
        if owner_ref is None:
            return []
        template = deployments[owner_ref]
        assert isinstance(template, Workload)
        if set(template.depends_on) != set(pod.depends_on):
            return [
                Issue(
                    Code.GENERATED_POD_MISMATCH,
                    pod.ref,
                    f"Pod is owned by Deployment {owner_ref.qname} but its depends-on "
                    f"{_fmt_deps(pod.depends_on)} differs from the template's "
                    f"{_fmt_deps(template.depends_on)}",
                )
            ]
        return []

    def _finish(self, d: Decision, t0: float) -> Decision:
        d.timings["total_ms"] = (time.perf_counter() - t0) * 1000.0
        if not d.allowed and self.config.mode == "audit":
            d.allowed = True
            d.would_deny = True
            for reason in [*d.issues, *d.violations]:
                text = (
                    first_line(format_decision_message([reason], []))
                    if isinstance(reason, Issue)
                    else first_line(format_decision_message([], [reason]))
                )
                d.warnings.append(f"[audit] would deny: {text}")
        self.stats.record(d)
        return d


def _api_version(gvk: dict) -> str:
    group, version = gvk.get("group") or "", gvk.get("version") or "v1"
    return f"{group}/{version}" if group else version


def _fmt_deps(deps: Any) -> str:
    """``[ns/db, ns/cache]`` instead of a list of Python tuples."""
    names = sorted(f"{d[0]}/{d[1]}" if isinstance(d, tuple) else str(d) for d in deps)
    return "[" + ", ".join(names) + "]"


def _request_ref(req: dict) -> Ref:
    gvk = req.get("kind") or {}
    obj = req.get("object") if isinstance(req.get("object"), dict) else {}
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    return Ref(
        gvk.get("kind") or "Unknown",
        req.get("namespace") or meta.get("namespace") or "default",
        req.get("name") or meta.get("name") or "<unnamed>",
    )


def _response(review: dict, uid: str, d: Decision) -> dict:
    resp: dict[str, Any] = {"uid": uid, "allowed": d.allowed}
    if not d.allowed:
        resp["status"] = {
            "status": "Failure",
            "code": 403,
            "reason": "Forbidden",
            "message": d.message,
        }
    warnings = [w if len(w) <= 250 else w[:249] + "…" for w in d.warnings][:5]
    if warnings:
        resp["warnings"] = warnings
    return {
        "apiVersion": review.get("apiVersion") or "admission.k8s.io/v1",
        "kind": "AdmissionReview",
        "response": resp,
    }


def _log_decision(req: dict, d: Decision) -> None:
    import json

    ref = _request_ref(req)
    log.info(
        json.dumps(
            {
                "event": "admission",
                "uid": req.get("uid"),
                "op": req.get("operation"),
                "resource": str(ref),
                "allowed": d.allowed,
                "would_deny": d.would_deny,
                "codes": d.codes,
                "note": d.note,
                **{k: round(v, 3) for k, v in d.timings.items()},
            }
        )
    )
