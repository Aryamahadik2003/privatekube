"""Live experiments on a real cluster: scenario replay (RQ1), race (section 4) and the
possible-vs-actual exposure demo with mock services (section 6).

Everything goes through the real kube-apiserver -> TLS -> webhook path as impersonated personas.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import builders as b
from .audit import audit_objects
from .builders import DEFAULT_NS, expand
from .evaluation import metrics
from .livekube import (
    ENFORCE_LABEL,
    KubeClient,
    Outcome,
    harden_for_fast_teardown,
    retarget,
)
from .scenarios import load_scenarios, parse_ref, run_scenario

SCEN_PREFIX = "rt"


def _slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")[:limit].rstrip("-")


def _live_object(item: dict, ns: str) -> dict:
    """Scenario shorthand -> manifest addressed to the live namespace."""
    return harden_for_fast_teardown(retarget(expand(item, DEFAULT_NS), DEFAULT_NS, ns))


def _node_token(ref_text: str, scn_ns: str, live_ns: str) -> str:
    ref = parse_ref(ref_text, scn_ns)
    ns = live_ns if ref.namespace == scn_ns else ref.namespace
    return f"{ref.kind} {ns}/{ref.name}"


def _in_order(text: str, tokens: list[str]) -> bool:
    pos = 0
    for token in tokens:
        idx = text.find(token, pos)
        if idx < 0:
            return False
        pos = idx + len(token)
    return True


def _live_checks(step: dict, out: Outcome, scn_ns: str, live_ns: str) -> dict[str, Any]:
    text = out.message
    checks: dict[str, Any] = {"codes_ok": None, "path_ok": None, "message_ok": None}
    if "codes" in step:
        checks["codes_ok"] = all(c in text for c in step["codes"])
    with_path = [v for v in step.get("violations", []) if "path" in v]
    if with_path:
        checks["path_ok"] = all(
            _in_order(text, [_node_token(p, scn_ns, live_ns) for p in v["path"]])
            for v in with_path
        )
    if "message_contains" in step:
        checks["message_ok"] = all(s in text for s in step["message_contains"])
    return checks


def _live_message_complete(step: dict, out: Outcome, scn_ns: str, live_ns: str) -> Optional[bool]:
    viols = step.get("violations")
    if out.allowed or not viols:
        return None
    for v in viols:
        needles = [_node_token(v["source"], scn_ns, live_ns),
                   _node_token(v["endpoint"], scn_ns, live_ns)]
        needles += [_node_token(p, scn_ns, live_ns) for p in v.get("path", [])]
        if not all(n in out.message for n in needles):
            return False
        if "mismatch:" not in out.message or out.message.count('"') < 2:
            return False
    return True


def run_replay(
    kc: KubeClient,
    scenarios_dir: str | Path,
    analyzer: str = "full",
    only: Optional[list[str]] = None,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Replay the whole scenario corpus on the cluster and compare with the offline engine."""
    scenarios = load_scenarios(scenarios_dir)
    if only:
        scenarios = [s for s in scenarios if s["name"] in only]
    records: list[dict] = []
    created: list[str] = []
    run_id = time.strftime("%H%M%S")
    for idx, scn in enumerate(scenarios, 1):
        scn_ns = scn.get("namespace", DEFAULT_NS)
        live_ns = f"{SCEN_PREFIX}{idx:02d}-{_slug(scn['name'], 40)}-{run_id}"
        created.append(live_ns)
        offline = run_scenario(scn, analyzer)
        offline_by_step = {(r["step"], r["resource"], r["actor"]): r
                           for r in offline if r["kind"] == "decision"}
        kc.ensure_namespace(live_ns, {})  # not enforced yet: setup happens first
        kc.bind_personas(live_ns)
        setup_fail: list[str] = []
        if analyzer == "full":
            kc.patch_namespace_labels(live_ns, {ENFORCE_LABEL: "true"})
            time.sleep(0.4)
        for item in scn.get("setup", []):
            out = kc.apply(_live_object(item, live_ns), "operator")
            if not out.allowed:
                setup_fail.append(out.message[:200])
        if analyzer != "full":  # baseline analyzer may legitimately reject some setup objects
            kc.patch_namespace_labels(live_ns, {ENFORCE_LABEL: "true"})
            time.sleep(0.4)
        log(f"[{idx:02d}/{len(scenarios)}] {scn['name']} -> {live_ns}"
            + (f"  SETUP DENIED: {setup_fail}" if setup_fail else ""))
        for sidx, step in enumerate(scn["steps"]):
            if "race" in step:
                records.append({"kind": "race-skipped", "scenario": scn["name"], "step": sidx,
                                "note": "covered by `pfw live race`"})
                continue
            actor = step.get("actor", "developer")
            if "delete" in step:
                obj = _live_object(step["delete"], live_ns)
                out = kc.delete(obj["kind"], live_ns, obj["metadata"]["name"], actor)
            else:
                obj = _live_object(step["apply"], live_ns)
                out = kc.apply(obj, actor)
            expect = step["expect"]
            got = "allow" if out.allowed else "deny"
            checks = _live_checks(step, out, scn_ns, live_ns)
            complete = _live_message_complete(step, out, scn_ns, live_ns)
            resource = f"{obj['kind']}/{obj['metadata']['name']}"
            off = offline_by_step.get((sidx, resource, actor))
            infra_error = out.webhook_error or out.rbac_error or out.other_error
            ok = (got == expect and not infra_error
                  and all(v is not False for v in checks.values()) and complete is not False)
            records.append({
                "kind": "decision", "scenario": scn["name"], "tags": list(scn["tags"]),
                "step": sidx, "analyzer": analyzer, "actor": actor, "resource": resource,
                "namespace": live_ns, "expect": expect, "truth": step.get("truth", expect),
                "got": got, "ok": ok, **checks, "message_complete": complete,
                "known_limitation": step.get("known_limitation"),
                "offline_got": off["got"] if off else None,
                "agrees_with_offline": (off["got"] == got) if off else None,
                "http_status": out.status, "webhook_error": out.webhook_error,
                "rbac_error": out.rbac_error, "other_error": out.other_error,
                "latency_ms": round(out.ms, 2), "retries": out.retries,
                "warnings": out.warnings, "message": out.message,
            })
            flag = "ok " if ok else "BAD"
            log(f"      step {sidx}: {actor:9s} {resource:40s} expect={expect:5s} "
                f"got={got:5s} [{flag}] ({out.ms:.0f} ms)")
    decisions = [r for r in records if r["kind"] == "decision"]
    summary = {
        "analyzer": analyzer,
        "scenarios": len(scenarios),
        "metrics_vs_expected": metrics(records, "expect"),
        "metrics_vs_truth": metrics(records, "truth"),
        "all_checks_ok": all(r["ok"] for r in decisions),
        "agree_with_offline": sum(1 for r in decisions if r["agrees_with_offline"]),
        "compared_with_offline": sum(1 for r in decisions if r["agrees_with_offline"] is not None),
        "infrastructure_errors": sum(
            1 for r in decisions if r["webhook_error"] or r["rbac_error"] or r["other_error"]
        ),
        "namespaces": created,
    }
    return {"summary": summary, "records": records}


# ------------------------------------------------------------------------------ race


def run_race(
    kc: KubeClient,
    scenarios_dir: str | Path,
    trials: int = 40,
    sequential_trials: int = 10,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Live concurrency test (proposal section 4): fire the two individually-safe updates of the
    `concurrent-updates-race` scenario at the same instant and see whether both are admitted
    (the documented limitation), then confirm the audit finds the combined violation. A
    sequential control shows the second update is correctly denied once the first has landed."""
    scn = next(s for s in load_scenarios(scenarios_dir) if s["name"] == "concurrent-updates-race")
    race_step = next(s for s in scn["steps"] if "race" in s)["race"]
    run_id = time.strftime("%H%M%S")
    namespaces: list[str] = []

    def fresh(tag: str, i: int) -> str:
        ns = f"race-{tag}{i:02d}-{run_id}"
        namespaces.append(ns)
        kc.ensure_namespace(ns, {ENFORCE_LABEL: "true"})
        kc.bind_personas(ns)
        time.sleep(0.15)
        for item in scn["setup"]:
            out = kc.apply(_live_object(item, ns), "operator")
            if not out.allowed:
                raise RuntimeError(f"race setup denied in {ns}: {out.message}")
        return ns

    rows: list[dict] = []
    for i in range(trials):
        ns = fresh("c", i)
        objs = [(_live_object(sub["apply"], ns), sub.get("actor", "developer"))
                for sub in race_step]
        barrier = threading.Barrier(len(objs))
        outcomes: list[Optional[Outcome]] = [None] * len(objs)

        def worker(k: int, objs: list = objs, barrier: threading.Barrier = barrier,
                   outcomes: list = outcomes) -> None:
            obj, actor = objs[k]
            outcomes[k] = kc.apply(obj, actor, barrier=barrier)

        threads = [threading.Thread(target=worker, args=(k,)) for k in range(len(objs))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        report = audit_objects(kc.list_objects(ns))
        both = all(o is not None and o.allowed for o in outcomes)
        rows.append({
            "mode": "concurrent", "namespace": ns,
            "admitted": [bool(o and o.allowed) for o in outcomes],
            "both_admitted": both, "violations_after": len(report.violations),
            "latency_ms": [round(o.ms, 1) if o else None for o in outcomes],
        })
        log(f"  concurrent {i + 1:02d}/{trials}: admitted={rows[-1]['admitted']} "
            f"violations_after={len(report.violations)}")
    for i in range(sequential_trials):
        ns = fresh("s", i)
        outs = [kc.apply(_live_object(sub["apply"], ns), sub.get("actor", "developer"))
                for sub in race_step]
        report = audit_objects(kc.list_objects(ns))
        rows.append({
            "mode": "sequential", "namespace": ns, "admitted": [o.allowed for o in outs],
            "both_admitted": all(o.allowed for o in outs),
            "violations_after": len(report.violations),
            "latency_ms": [round(o.ms, 1) for o in outs],
        })
        log(f"  sequential {i + 1:02d}/{sequential_trials}: admitted={rows[-1]['admitted']} "
            f"violations_after={len(report.violations)}")
    conc = [r for r in rows if r["mode"] == "concurrent"]
    seq = [r for r in rows if r["mode"] == "sequential"]
    summary = {
        "concurrent_trials": len(conc),
        "concurrent_both_admitted": sum(r["both_admitted"] for r in conc),
        "concurrent_violation_present": sum(r["violations_after"] > 0 for r in conc),
        "sequential_trials": len(seq),
        "sequential_both_admitted": sum(r["both_admitted"] for r in seq),
        "sequential_violation_present": sum(r["violations_after"] > 0 for r in seq),
        "audit_catches_every_combined_violation": all(
            r["violations_after"] > 0 for r in rows if r["both_admitted"]
        ),
    }
    return {"summary": summary, "rows": rows, "namespaces": namespaces}


# ------------------------------------------------------------------------------ mock demo

MOCK_IMAGE = "localhost/privacyfw:dev"
MOCK_PORT = 8080


def _mock_deployment(name: str, ns: str, *, records: int = 0, upstreams: tuple[str, ...] = (),
                     active: bool = False, pvcs: tuple[str, ...] = (),
                     depends_on: tuple[str, ...] = ()) -> dict:
    dep = b.deployment(name, ns, pvcs=pvcs, depends_on=list(depends_on) or None)
    spec = dep["spec"]["template"]["spec"]
    container = spec["containers"][0]
    container.update({
        "image": MOCK_IMAGE, "imagePullPolicy": "IfNotPresent",
        "command": ["python", "-m", "privacyfw.mockservice"],
        "ports": [{"containerPort": MOCK_PORT}],
        "env": [
            {"name": "MOCK_NAME", "value": name}, {"name": "PORT", "value": str(MOCK_PORT)},
            {"name": "MOCK_RECORDS", "value": str(records)},
            {"name": "MOCK_UPSTREAMS", "value": ",".join(upstreams)},
            {"name": "MOCK_ACTIVE", "value": "true" if active else "false"},
        ],
        "readinessProbe": {"httpGet": {"path": "/healthz", "port": MOCK_PORT},
                           "periodSeconds": 1},
    })
    return harden_for_fast_teardown(dep)


MOCK_VARIANTS: list[dict[str, Any]] = [
    {"name": "real-multihop-mismatch",
     "story": "backend declares db and really calls it; public Service has a different purpose",
     "declared": True, "active": True, "endpoint_purpose": "advertising"},
    {"name": "real-multihop-match",
     "story": "same real transfer, but the public Service is approved for the same purpose",
     "declared": True, "active": True, "endpoint_purpose": "medical"},
    {"name": "unused-path-mismatch",
     "story": "backend declares db but never calls it at runtime; public Service mismatches",
     "declared": True, "active": False, "endpoint_purpose": "advertising"},
    {"name": "public-only-used-path",
     "story": "backend calls db's public-only endpoint; no patient record reaches ads",
     "declared": True, "active": True, "upstream_path": "public",
     "endpoint_purpose": "advertising"},
    {"name": "undeclared-real-transfer",
     "story": "backend really calls db but never declared it (the documented false negative)",
     "declared": False, "active": True, "endpoint_purpose": "advertising"},
]


def _mock_manifests(ns: str, variant: dict[str, Any]) -> list[tuple[dict, str]]:
    """(manifest, actor) in the order a team would apply them; the last one is the public
    Service whose admission is the decision under test."""
    backend_deps = (f"{ns}/db",) if variant["declared"] else ()
    return [
        (b.pvc("patients", ns, sensitive=True, purpose="medical"), "operator"),
        (_mock_deployment("db", ns, records=3, pvcs=("patients",)), "developer"),
        (b.service("db", ns, selects="db", port=MOCK_PORT), "developer"),
        (_mock_deployment("backend", ns, active=variant["active"], depends_on=backend_deps,
                          upstreams=(f"http://db:{MOCK_PORT}/"
                                     f"{variant.get('upstream_path', 'records')}",)),
         "developer"),
        (b.service("ads", ns, type="LoadBalancer", selects="backend",
                   purpose=variant["endpoint_purpose"], port=MOCK_PORT), "operator"),
    ]


def _proxy_get(kc: KubeClient, ns: str, service: str, path: str) -> dict:
    r = kc.request(
        "GET", f"/api/v1/namespaces/{ns}/services/{service}:{MOCK_PORT}/proxy/{path.lstrip('/')}"
    )
    return r.data if r.status == 200 and isinstance(r.data, dict) else {"error": r.status}


def run_mock_demo(kc: KubeClient, log: Callable[[str], None] = print) -> dict[str, Any]:
    """For each variant, ask the three questions that matter side by side:

    * audit        what a whole-namespace graph audit says about the *observed* deployment
    * enforcement  what the webhook decides when the same manifests are applied to an enforced
                   namespace (is the public Service admitted?)
    * actual       how many sensitive records really reach the public Service when we call it
    """
    run_id = time.strftime("%H%M%S")
    results: list[dict] = []
    for variant in MOCK_VARIANTS:
        slug = _slug(variant["name"], 30)
        obs_ns, enf_ns = f"mock-obs-{slug}-{run_id}", f"mock-enf-{slug}-{run_id}"
        row: dict[str, Any] = {**variant, "observe_ns": obs_ns, "enforce_ns": enf_ns}
        # --- enforced namespace: what does the firewall decide?
        kc.ensure_namespace(enf_ns, {ENFORCE_LABEL: "true"})
        kc.bind_personas(enf_ns)
        time.sleep(0.4)
        decisions = []
        for obj, actor in _mock_manifests(enf_ns, variant):
            out = kc.apply(obj, actor)
            decisions.append({"resource": f"{obj['kind']}/{obj['metadata']['name']}",
                              "allowed": out.allowed, "status": out.status,
                              "message": out.message if not out.allowed else ""})
        row["enforcement"] = decisions
        row["firewall_decision"] = "allow" if decisions[-1]["allowed"] else "deny"
        # --- observe namespace: same manifests, nothing enforced, so the traffic can really flow
        kc.ensure_namespace(obs_ns, {})
        kc.bind_personas(obs_ns)
        for obj, actor in _mock_manifests(obs_ns, variant):
            out = kc.apply(obj, actor)
            if not out.allowed:
                raise RuntimeError(f"observe namespace apply failed: {out.message}")
        report = audit_objects(kc.list_objects(obs_ns))
        row["audit_violations"] = [
            {"source": v.source.qname, "endpoint": v.endpoint.qname,
             "path": [n.qname for n in v.path]} for v in report.violations
        ]
        ready = kc.wait_for_all_pods_running(obs_ns, 2, timeout=120)
        row["pods_ready"] = ready
        got: dict = {"error": "pods not ready"}
        attempts = 0
        if ready:
            # kube-proxy may need a moment to program a new ClusterIP, so the first in-cluster
            # call can be refused. Probe at least 4 times, up to 40, stopping once data flows;
            # a path that never carries data (unused dependency) stays at 0 for every probe.
            for attempts in range(1, 41):
                got = _proxy_get(kc, obs_ns, "ads", "export")
                if got.get("records") or got.get("public_data"):
                    break
                if attempts >= 4 and not variant["active"]:
                    break
                time.sleep(1.0)
        row["probe_attempts"] = attempts
        recs = got.get("records", []) if isinstance(got, dict) else []
        row["actual_records_at_public_service"] = len(recs)
        row["actual_sample"] = recs[:1]
        row["public_data_at_public_service"] = got.get("public_data", [])
        row["db_stats"] = _proxy_get(kc, obs_ns, "db", "stats") if ready else {}
        row["backend_stats"] = _proxy_get(kc, obs_ns, "ads", "stats") if ready else {}
        row["actual_exposure"] = len(recs) > 0
        if variant["name"] == "public-only-used-path":
            row["validated"] = (
                row["firewall_decision"] == "deny" and bool(row["audit_violations"])
                and len(recs) == 0
                and row["public_data_at_public_service"] == ["PUBLIC-CATALOG-V1"]
                and row["db_stats"].get("public_requests", 0) > 0
                and row["db_stats"].get("served_records", 0) == 0
                and row["backend_stats"].get("upstream_calls", 0) > 0
            )
        else:
            row["validated"] = ready and row["firewall_decision"] == (
                "deny" if variant["endpoint_purpose"] != "medical" and variant["declared"]
                else "allow"
            ) and len(recs) == (3 if variant["active"] else 0)
        results.append(row)
        log(f"  {variant['name']:28s} firewall={row['firewall_decision']:5s} "
            f"audit_violations={len(report.violations)}  actual_records={len(recs)} "
            f"validated={row['validated']}")
    for row in results:
        decision_deny = row["firewall_decision"] == "deny"
        policy_unsafe = row["actual_exposure"] and row["endpoint_purpose"] != "medical"
        row["classification"] = (
            "true positive" if decision_deny and policy_unsafe else
            ("false positive (used path, public-only payload)" if row["name"] ==
             "public-only-used-path" else "false positive (possible path, no actual transfer)")
            if decision_deny and not row["actual_exposure"] else
            "false negative (undeclared dependency)" if (not decision_deny) and policy_unsafe else
            "true negative"
        )
    return {"variants": results,
            "namespaces": [r["observe_ns"] for r in results] + [r["enforce_ns"] for r in results]}


# ------------------------------------------------------------------------------ fail closed


def run_failclosed(kc: KubeClient, context: str, log: Callable[[str], None] = print
                   ) -> dict[str, Any]:
    """Proposal section 4: "Failed analysis will reject managed requests, with bounded timeouts
    and narrowly-scoped rules." Two failures are injected on the real cluster and always undone:

    * the webhook is scaled to zero      -> requests in enforced namespaces are rejected by the
                                            apiserver (failurePolicy: Fail); other namespaces and
                                            kube-system are unaffected (narrow scope)
    * the webhook loses read access      -> it cannot analyse and must itself answer *deny*
                                            (INTERNAL_ERROR, uid echoed), not allow
    """
    from .livekube import WEBHOOK_DEPLOY, WEBHOOK_NS, kubectl

    run_id = time.strftime("%H%M%S")
    enforced, free = f"fc-enforced-{run_id}", f"fc-free-{run_id}"
    kc.ensure_namespace(enforced, {ENFORCE_LABEL: "true"})
    kc.ensure_namespace(free, {})
    for ns in (enforced, free):
        kc.bind_personas(ns)
    time.sleep(0.4)
    probe = {ns: b.service("probe", ns) for ns in (enforced, free)}
    results: dict[str, Any] = {"namespaces": [enforced, free], "checks": []}

    def check(name: str, ok: bool, detail: str) -> None:
        results["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        log(f"  [{'ok ' if ok else 'BAD'}] {name}: {detail}")

    def apply_fresh(ns: str, retries: int = 0) -> Outcome:
        kc.request("DELETE", kc.item("Service", ns, "probe"))
        return kc.apply(probe[ns], "developer", retries=retries)

    out = apply_fresh(enforced)
    check("baseline: webhook healthy, harmless Service admitted in enforced namespace",
          out.allowed, f"HTTP {out.status}")
    try:
        # 1) webhook unavailable
        kubectl("-n", WEBHOOK_NS, "scale", f"deploy/{WEBHOOK_DEPLOY}", "--replicas=0",
                context=context)
        kubectl("-n", WEBHOOK_NS, "wait", "--for=delete", "pod", "-l", "app=pfw-webhook",
                "--timeout=60s", context=context, check=False)
        t0 = time.perf_counter()
        out = apply_fresh(enforced)
        elapsed = time.perf_counter() - t0
        check("webhook down: request in the enforced namespace is rejected (fail closed)",
              not out.allowed and out.webhook_error, f"HTTP {out.status} in {elapsed:.2f}s")
        results["down_enforced_seconds"] = round(elapsed, 3)
        check("webhook down: rejection is prompt (bounded timeout, 5 s webhook timeout)",
              elapsed < 10.0, f"{elapsed:.2f}s")
        out = apply_fresh(free)
        check("webhook down: a namespace that is not enforced is unaffected (narrow scope)",
              out.allowed, f"HTTP {out.status}")
        r = kc.request("POST", "/api/v1/namespaces/default/services",
                       {"apiVersion": "v1", "kind": "Service",
                        "metadata": {"name": f"fc-probe-{run_id}"},
                        "spec": {"selector": {"app": "x"}, "ports": [{"port": 80}]}},
                       params={"dryRun": "All"})
        check("webhook down: the default namespace is unaffected", r.status == 201,
              f"HTTP {r.status}")
    finally:
        kubectl("-n", WEBHOOK_NS, "scale", f"deploy/{WEBHOOK_DEPLOY}", "--replicas=1",
                context=context)
        kubectl("-n", WEBHOOK_NS, "rollout", "status", f"deploy/{WEBHOOK_DEPLOY}",
                "--timeout=120s", context=context, timeout=150)
        time.sleep(3.0)
    out = apply_fresh(enforced, retries=3)
    check("webhook restored: harmless Service admitted again", out.allowed, f"HTTP {out.status}")

    # 2) webhook cannot read the API
    saved = kubectl("get", "clusterrolebinding", "pfw-webhook-reader", "-o", "json",
                    context=context)
    try:
        kubectl("delete", "clusterrolebinding", "pfw-webhook-reader", context=context)
        time.sleep(1.0)
        out = apply_fresh(enforced)
        check("API read forbidden: webhook answers deny (INTERNAL_ERROR), never allow",
              (not out.allowed) and "INTERNAL_ERROR" in out.message and "failing closed"
              in out.message and not out.webhook_error,
              f"HTTP {out.status}: {out.message.splitlines()[2] if out.message else ''}"[:200])
        results["api_forbidden_message"] = out.message
    finally:
        manifest = json.loads(saved)
        for key in ("resourceVersion", "uid", "creationTimestamp"):
            manifest["metadata"].pop(key, None)
        kubectl("apply", "-f", "-", context=context, input_text=json.dumps(manifest))
        time.sleep(1.0)
    out = apply_fresh(enforced, retries=3)
    check("access restored: harmless Service admitted again", out.allowed, f"HTTP {out.status}")
    results["all_ok"] = all(c["ok"] for c in results["checks"])
    kc.delete_namespace(enforced)
    kc.delete_namespace(free)
    return results


def write_json(path: str | Path, data: Any) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p
