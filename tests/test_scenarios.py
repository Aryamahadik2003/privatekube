"""The 30-scenario corpus is the project's ground-truth test suite (RQ1)."""

from pathlib import Path

import pytest
import yaml

from privacyfw.builders import expand
from privacyfw.effort import scenario_effort
from privacyfw.evaluation import metrics, run_corpus, summarize
from privacyfw.scenarios import (
    ScenarioError,
    load_scenarios,
    parse_ref,
    run_scenario,
    scenario_manifests,
)

SCENARIO_DIR = Path(__file__).resolve().parents[1] / "scenarios"
SCENARIOS = load_scenarios(SCENARIO_DIR)


def test_corpus_size_matches_the_proposal():
    # "approximately 20-30 Kubernetes configurations"
    assert 20 <= len(SCENARIOS) <= 35
    assert len({s["name"] for s in SCENARIOS}) == len(SCENARIOS)


def test_corpus_covers_every_category_named_in_the_proposal():
    tags = {t for s in SCENARIOS for t in s["tags"]}
    required = {
        "match", "mismatch", "private", "multi-hop", "cycle", "missing-metadata",
        "multi-source", "non-sensitive", "unresolved-reference", "update", "request-body",
        "omitted-dependency", "concurrency", "authorization",
    }
    assert required <= tags, required - tags


@pytest.mark.parametrize("scn", SCENARIOS, ids=[s["name"] for s in SCENARIOS])
def test_firewall_meets_every_manual_expectation(scn):
    for r in run_scenario(scn, "full"):
        assert r["ok"], {k: r.get(k) for k in (
            "step", "resource", "expect", "got", "codes", "codes_ok", "violations",
            "violations_ok", "path_ok", "message_ok", "message_complete", "message")}


def test_every_scenario_expands_to_wellformed_manifests():
    for scn in SCENARIOS:
        for m in scenario_manifests(scn):
            assert m["kind"] in {"PersistentVolumeClaim", "Pod", "Deployment", "Service"}
            assert m["metadata"]["name"] and m["metadata"]["namespace"]
            yaml.safe_dump(m)  # serializable as real YAML


@pytest.fixture(scope="module")
def corpus():
    return run_corpus(SCENARIO_DIR)


def test_firewall_has_no_false_positives_or_negatives_at_graph_level(corpus):
    m = metrics(corpus["records"]["full"], "expect")
    assert (m["fp"], m["fn"]) == (0, 0) and m["accuracy"] == 1.0
    assert m["path_checked"] >= 10 and m["path_correct"] == m["path_checked"]
    assert m["race_audits"] == 1 and m["race_audits_ok"] == 1


def test_baseline_misses_transitive_and_dependency_cases_but_never_overblocks(corpus):
    base = metrics(corpus["records"]["baseline"], "expect")
    full = metrics(corpus["records"]["full"], "expect")
    assert base["fp"] == 0
    assert base["fn"] >= 5  # multi-hop, cycle, multi-source, request-body, unresolved deps...
    assert base["accuracy"] < full["accuracy"]


def test_payload_precision_limits_are_reported_not_hidden(corpus):
    truth = metrics(corpus["records"]["full"], "truth")
    assert truth["fn"] == 1
    assert truth["fp"] == 1
    summary = summarize(corpus)
    names = [k["scenario"] for k in summary["known_limitations"]]
    assert names == [
        "omitted-dependency-known-miss",
        "public-only-database-flow-known-overblock",
    ]


def test_every_violation_rejection_explains_source_path_endpoint_and_mismatch(corpus):
    checked = [r for r in corpus["records"]["full"]
               if r["kind"] == "decision" and r["message_complete"] is not None]
    assert checked and all(r["message_complete"] for r in checked)


def test_concurrent_updates_each_pass_but_the_audit_catches_the_union(corpus):
    recs = [r for r in corpus["records"]["full"] if r["scenario"] == "concurrent-updates-race"]
    decisions = [r for r in recs if r["kind"] == "decision"]
    assert [r["got"] for r in decisions] == ["allow", "allow"]
    (audit,) = [r for r in recs if r["kind"] == "race-audit"]
    assert audit["got_violations"] == 1


def test_effort_metrics_are_computed_per_scenario_and_summarized(corpus):
    rows = corpus["effort"]["rows"]
    assert len(rows) == len(SCENARIOS)
    by_name = {r["scenario"]: r for r in rows}
    row = by_name["multihop-mismatch-deny"]
    assert row["operator_annotation_lines"] == 3  # sensitive + purpose + service purpose
    assert row["developer_annotation_lines"] == 1 and row["dependency_entries"] == 1
    assert 0 < row["overhead_pct"] < 100
    direct = scenario_effort(next(s for s in SCENARIOS if s["name"] == "private-access-allow"))
    assert direct["developer_annotation_lines"] == 1


def test_parse_ref_and_expand_reject_bad_input():
    assert parse_ref("pvc/x").short == "pvc/x"
    assert parse_ref("svc/other/x").namespace == "other"
    for bad in ("x", "foo/x", "pvc/a/b/c"):
        with pytest.raises(ScenarioError):
            parse_ref(bad)
    with pytest.raises(ValueError):
        expand({"pvc": {}, "svc": {}})
    with pytest.raises(ValueError):
        expand({"nope": {}})


def test_authoring_errors_surface_instead_of_passing_silently():
    bad = {
        "name": "bad", "tags": [],
        "setup": [{"pvc": {"name": "p", "sensitive": True}}],  # setup denied: no purpose
        "steps": [],
    }
    with pytest.raises(ScenarioError, match="setup resource"):
        run_scenario(bad, "full")
