"""Scenario corpus (proposal section 6): load, expand to real manifests, run through the
admission pipeline, and compare against manually specified expectations.

Scenario file format (YAML):

    name: multihop-mismatch-deny
    description: ...
    tags: [multi-hop, mismatch]
    setup:                       # applied as operator through admission; must be allowed
      - pvc:    {name: patients, sensitive: true, purpose: medical}
      - deploy: {name: db, pvcs: [patients]}
    steps:                       # each step is one counted admission decision
      - actor: developer         # developer | operator   (default developer)
        apply: {svc: {name: ads, type: LoadBalancer, selects: db, purpose: advertising}}
        expect: deny             # allow | deny           (manually specified, graph level)
        truth: deny              # optional: what is really unsafe (default = expect)
        codes: [PURPOSE_MISMATCH]
        violations:
          - {source: pvc/patients, endpoint: svc/ads, path: [pvc/patients, deploy/db, svc/ads]}
        message_contains: [medical, advertising]
        known_limitation: "why the graph cannot see it"
      - race:                    # two requests evaluated against the same snapshot
          - {actor: developer, apply: {...}, expect: allow}
          - {actor: developer, apply: {...}, expect: allow}
        expect_audit_violations: 1

Resource shorthand keys: pvc, deploy, pod, svc, raw (see builders.py). A step may also use
``delete: {svc: {name: x}}`` instead of ``apply``.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Optional

import yaml

from .admission import AdmissionController, Config, Decision
from .audit import audit_objects
from .builders import DEFAULT_NS, admission_review, expand
from .models import LONG_KIND, Ref
from .state import InMemoryClusterState, object_key


class ScenarioError(Exception):
    """The scenario file itself is wrong (authoring bug), not the firewall."""


def load_scenarios(directory: str | Path) -> list[dict]:
    scenarios: list[dict] = []
    for path in sorted(Path(directory).glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "name" not in data or "steps" not in data:
            raise ScenarioError(f"{path.name}: needs at least 'name' and 'steps'")
        data["file"] = path.name
        data.setdefault("tags", [])
        scenarios.append(data)
    return scenarios


def parse_ref(text: str, default_ns: str = DEFAULT_NS) -> Ref:
    """``pvc/patients`` or ``pvc/other-ns/patients`` -> Ref."""
    parts = text.split("/")
    if len(parts) == 2:
        kind, name = parts
        ns = default_ns
    elif len(parts) == 3:
        kind, ns, name = parts
    else:
        raise ScenarioError(f"bad resource reference {text!r}")
    if kind not in LONG_KIND:
        raise ScenarioError(f"unknown kind alias in {text!r}; use one of {sorted(LONG_KIND)}")
    return Ref(LONG_KIND[kind], ns, name)


def scenario_manifests(scn: dict) -> list[dict]:
    """Every manifest the scenario ends up applying, in order (setup then steps)."""
    ns = scn.get("namespace", DEFAULT_NS)
    out = [expand(item, ns) for item in scn.get("setup", [])]
    for step in scn["steps"]:
        subs = step["race"] if "race" in step else [step]
        for sub in subs:
            if "apply" in sub:
                out.append(expand(sub["apply"], ns))
    return out


# --------------------------------------------------------------------------- execution


def _submit(
    controller: AdmissionController,
    state: InMemoryClusterState,
    obj: dict,
    actor: str,
    delete: bool = False,
) -> Decision:
    kind, ns, name = object_key(obj)
    old = state.get(kind, ns, name)
    if delete:
        review = admission_review("DELETE", obj, old=copy.deepcopy(old), actor=actor)
        review["request"]["object"] = None
        decision = controller.decide(review["request"])
        state.delete(kind, ns, name)
        return decision
    operation = "UPDATE" if old is not None else "CREATE"
    review = admission_review(operation, obj, old=copy.deepcopy(old), actor=actor)
    decision = controller.decide(review["request"])
    if not decision.blocking:
        state.apply(obj)
    return decision


def _message_complete(d: Decision) -> Optional[bool]:
    """RQ3: does the rejection text carry source, endpoint, every path node and both
    purposes? Only meaningful for rejections caused by violations."""
    if not d.blocking or not d.violations:
        return None
    msg = d.message
    for v in d.violations:
        needles = [v.source.qname, v.endpoint.qname, *[n.qname for n in v.path]]
        if v.source_purpose is not None:
            needles.append(f'"{v.source_purpose}"')
        if v.endpoint_purpose is not None:
            needles.append(f'"{v.endpoint_purpose}"')
        if not all(n in msg for n in needles):
            return False
    return True


def _checks(step: dict, d: Decision, ns: str) -> dict[str, Optional[bool]]:
    checks: dict[str, Optional[bool]] = {
        "codes_ok": None,
        "violations_ok": None,
        "path_ok": None,
        "message_ok": None,
    }
    if "codes" in step:
        checks["codes_ok"] = set(step["codes"]) <= set(d.codes)
    if "violations" in step:
        expected = step["violations"]
        actual = {v.key: v for v in d.violations}
        keys = {(parse_ref(e["source"], ns), parse_ref(e["endpoint"], ns)) for e in expected}
        checks["violations_ok"] = set(actual) == keys and len(actual) == len(expected)
        with_path = [e for e in expected if "path" in e]
        if with_path:
            checks["path_ok"] = all(
                (key := (parse_ref(e["source"], ns), parse_ref(e["endpoint"], ns))) in actual
                and list(actual[key].path) == [parse_ref(p, ns) for p in e["path"]]
                for e in with_path
            )
    if "message_contains" in step:
        checks["message_ok"] = all(s in d.message for s in step["message_contains"])
    return checks


def _record(
    scn: dict, idx: int, step: dict, obj: dict, d: Decision, analyzer: str, ns: str
) -> dict[str, Any]:
    expect = step["expect"]
    if expect not in ("allow", "deny"):
        raise ScenarioError(f"{scn['name']} step {idx}: expect must be allow|deny")
    got = "deny" if d.blocking else "allow"
    checks = _checks(step, d, ns)
    complete = _message_complete(d)
    ok = got == expect and all(v is not False for v in checks.values()) and complete is not False
    return {
        "kind": "decision",
        "scenario": scn["name"],
        "tags": list(scn["tags"]),
        "step": idx,
        "analyzer": analyzer,
        "actor": step.get("actor", "developer"),
        "resource": object_key(obj)[0] + "/" + object_key(obj)[2],
        "expect": expect,
        "truth": step.get("truth", expect),
        "got": got,
        "ok": ok,
        **checks,
        "message_complete": complete,
        "known_limitation": step.get("known_limitation"),
        "codes": d.codes,
        "violations": [
            {
                "source": v.source.short,
                "endpoint": v.endpoint.short,
                "path": [n.short for n in v.path],
            }
            for v in d.violations
        ],
        "message": d.message,
        "timings": {k: round(x, 4) for k, x in d.timings.items()},
    }


def _run_race(
    scn: dict, idx: int, step: dict, state: InMemoryClusterState, config: Config, ns: str
) -> list[dict]:
    """Two requests that each see the *same* cluster snapshot: both can be admitted even
    though their union violates the policy (proposal section 4, documented limitation)."""
    snapshot = state.clone()
    records: list[dict] = []
    admitted: list[dict] = []
    for sub in step["race"]:
        local = AdmissionController(snapshot.clone(), config)
        obj = expand(sub["apply"], ns)
        decision = _submit(local, local.state, obj, sub.get("actor", "developer"))  # type: ignore[arg-type]
        records.append(_record(scn, idx, sub, obj, decision, config.analyzer, ns))
        if not decision.blocking:
            admitted.append(obj)
    for obj in admitted:
        state.apply(obj)
    report = audit_objects(
        state.all_objects(), include_dependencies=config.analyzer != "baseline"
    )
    expected = int(step.get("expect_audit_violations", 0))
    records.append(
        {
            "kind": "race-audit",
            "scenario": scn["name"],
            "tags": list(scn["tags"]),
            "step": idx,
            "analyzer": config.analyzer,
            "expect_violations": expected,
            "got_violations": len(report.violations),
            "ok": len(report.violations) == expected,
        }
    )
    return records


def run_scenario(scn: dict, analyzer: str = "full") -> list[dict]:
    ns = scn.get("namespace", DEFAULT_NS)
    config = Config(analyzer=analyzer)
    state = InMemoryClusterState()
    controller = AdmissionController(state, config)

    for item in scn.get("setup", []):
        obj = expand(item, ns)
        d = _submit(controller, state, obj, "operator")
        if d.blocking:
            if analyzer == "full":
                raise ScenarioError(
                    f"{scn['name']}: setup resource {object_key(obj)} was denied:\n{d.message}"
                )
            state.apply(obj)  # keep the cluster identical for the baseline analyzer

    records: list[dict] = []
    for idx, step in enumerate(scn["steps"]):
        if "race" in step:
            records.extend(_run_race(scn, idx, step, state, config, ns))
            continue
        delete = "delete" in step
        obj = expand(step["delete" if delete else "apply"], ns)
        d = _submit(controller, state, obj, step.get("actor", "developer"), delete=delete)
        records.append(_record(scn, idx, step, obj, d, analyzer, ns))
    return records
