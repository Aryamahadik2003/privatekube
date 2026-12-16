"""Pure helpers of the live (real-cluster) tooling; nothing here needs a cluster."""

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from privacyfw import builders as b
from privacyfw import mockservice
from privacyfw.cli import _env_pairs, build_parser
from privacyfw.livebench import LABELS, _tag, _webhook_side
from privacyfw.livekube import (
    Response,
    _pod_ready,
    classify,
    harden_for_fast_teardown,
    merge_for_update,
    retarget,
)
from privacyfw.livereport import render_mock, render_race, render_replay
from privacyfw.livetests import (
    MOCK_VARIANTS,
    _in_order,
    _mock_manifests,
    _node_token,
    _slug,
)


def test_retarget_rewrites_namespace_and_qualified_dependencies_only():
    dep = b.deployment("backend", "demo", depends_on=["db", "other/x"])
    out = retarget(dep, "demo", "rt01")
    assert out["metadata"]["namespace"] == "rt01"
    ann = out["spec"]["template"]["metadata"]["annotations"]["privacy.example.org/depends-on"]
    assert ann == "rt01/db,other/x"
    assert dep["metadata"]["namespace"] == "demo"          # input untouched
    assert out["metadata"]["name"] == "backend"


def test_retarget_leaves_lookalike_names_alone():
    svc = b.service("demo-api", "demo", purpose="demo/x")
    assert retarget(svc, "demo", "n2")["metadata"]["name"] == "demo-api"


def test_classify_separates_policy_denial_from_infrastructure_errors():
    denied = classify(Response(403, {"message": 'admission webhook "w" denied the request: '
                                                 'Denied by the firewall'}), "CREATE")
    assert not denied.allowed and denied.message == "Denied by the firewall"
    assert not (denied.rbac_error or denied.webhook_error or denied.other_error)
    rbac = classify(Response(403, {"message": 'User "bob" cannot create services'}), "CREATE")
    assert rbac.rbac_error and not rbac.allowed
    hook = classify(Response(500, {"message": 'failed calling webhook "w": timeout'}), "CREATE")
    assert hook.webhook_error
    other = classify(Response(404, {"message": "not found"}), "UPDATE")
    assert other.other_error and not other.allowed
    assert classify(Response(201, {}), "CREATE").allowed


def test_merge_for_update_replaces_annotations_and_keeps_immutable_server_fields():
    live = b.pvc("patients", "n", sensitive=True, purpose="medical")
    live["metadata"].update({"resourceVersion": "9", "uid": "u"})
    live["spec"]["volumeName"] = "pv-1"
    live["status"] = {"phase": "Bound"}
    desired = b.pvc("patients", "n")  # annotations removed
    out = merge_for_update(live, desired)
    assert "annotations" not in out["metadata"] and out["metadata"]["resourceVersion"] == "9"
    assert out["spec"]["volumeName"] == "pv-1" and "status" not in out


def test_merge_for_update_service_keeps_cluster_ip_but_takes_type_and_selector():
    live = b.service("s", "n", selects="a")
    live["spec"]["clusterIP"] = "10.0.0.1"
    desired = b.service("s", "n", type="LoadBalancer", selects="b", purpose="x")
    out = merge_for_update(live, desired)
    assert out["spec"]["clusterIP"] == "10.0.0.1"
    assert out["spec"]["type"] == "LoadBalancer" and out["spec"]["selector"] == {"app": "b"}
    assert out["metadata"]["annotations"]["privacy.example.org/purpose"] == "x"


def test_harden_sets_zero_grace_period():
    assert harden_for_fast_teardown(b.deployment("d"))["spec"]["template"]["spec"][
        "terminationGracePeriodSeconds"] == 0
    assert harden_for_fast_teardown(b.pod("p"))["spec"]["terminationGracePeriodSeconds"] == 0


def test_pod_ready_requires_ready_condition():
    assert not _pod_ready({"status": {"phase": "Running"}})
    assert _pod_ready({"status": {"phase": "Running",
                                  "conditions": [{"type": "Ready", "status": "True"}]}})
    assert not _pod_ready({"status": {"phase": "Pending",
                                      "conditions": [{"type": "Ready", "status": "True"}]}})


def test_in_order_and_node_tokens():
    assert _in_order("a b c", ["a", "b", "c"]) and not _in_order("a b c", ["c", "a"])
    assert _node_token("pvc/patients", "demo", "rt1") == "PersistentVolumeClaim rt1/patients"
    assert _node_token("svc/other/x", "demo", "rt1") == "Service other/x"
    assert _slug("Some_Name here!!") == "some-name-here"


def test_env_pairs_and_cli_parsing():
    assert _env_pairs(["A=1", "B=", "C"]) == {"A": "1", "B": "", "C": None}
    ns = build_parser().parse_args(["live", "bench", "--sizes", "10", "--env", "X=1"])
    assert ns.sizes == [10] and ns.env == ["X=1"] and ns.runs == 3 and ns.warmup == 20
    ns = build_parser().parse_args(["serve", "--serialize", "--analyzer", "baseline",
                                    "--no-api-keepalive", "--bench-endpoints"])
    assert ns.serialize and ns.analyzer == "baseline" and not ns.api_keepalive
    assert ns.bench_endpoints


def test_bench_labels_select_exactly_one_webhook_per_condition():
    assert LABELS["full"]["privacy.example.org/enforce"] == "true"
    assert LABELS["none"]["privacy.example.org/enforce"] is None
    assert LABELS["allow-only"]["privacy.example.org/bench"] == "allow-only"
    assert _tag({"n_services": 10, "density": 2, "path_len": 5, "sources": 1}) == "n10-d2-p5-s1"


def test_webhook_side_drops_warmup_when_counts_line_up():
    ev = [{"resource": "Deployment/ns/incoming", "api_read_ms": float(i), "analysis_ms": 1.0,
           "total_ms": float(i)} for i in range(6)]
    got = _webhook_side(ev, "ns", runs=2, warmup=1, measured=2)
    assert got["api_read_ms"]["n"] == 4
    assert _webhook_side([], "ns", 1, 1, 1) == {}


def test_mock_variants_cover_all_five_outcomes_and_manifests_are_valid():
    names = {v["name"] for v in MOCK_VARIANTS}
    assert len(names) == 5
    assert "public-only-used-path" in names
    for v in MOCK_VARIANTS:
        manifests = _mock_manifests("ns", v)
        assert manifests[-1][0]["kind"] == "Service"          # the decision under test
        backend = next(o for o, _ in manifests if o["metadata"]["name"] == "backend")
        has_dep = "annotations" in backend["spec"]["template"]["metadata"]
        assert has_dep == v["declared"]


def test_mockservice_serves_records_and_forwards_only_when_active(monkeypatch):
    def serve(**env):
        for k, v in env.items():
            monkeypatch.setattr(mockservice, k, v)
        server = ThreadingHTTPServer(("127.0.0.1", 0), mockservice.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_port}"

    def get(url):
        with urllib.request.urlopen(url, timeout=3) as r:
            return json.loads(r.read())

    db, db_url = serve(RECORDS=3, NAME="db")
    try:
        assert len(get(db_url + "/records")["records"]) == 3
        assert get(db_url + "/public") == {"records": [],
                                           "public_data": "PUBLIC-CATALOG-V1"}
        # module-level config is shared in-process, so RECORDS stays 3 for the db handler
        be, be_url = serve(NAME="backend", ACTIVE=True, UPSTREAMS=[db_url + "/records"])
        try:
            assert len(get(be_url + "/export")["records"]) == 3
        finally:
            be.shutdown()
            be.server_close()
        public_backend, public_url = serve(NAME="backend", ACTIVE=True,
                                           UPSTREAMS=[db_url + "/public"])
        try:
            public_export = get(public_url + "/export")
            assert public_export["records"] == []
            assert public_export["public_data"] == ["PUBLIC-CATALOG-V1"]
            assert mockservice.STATS["public_requests"] > 0
        finally:
            public_backend.shutdown()
            public_backend.server_close()
        monkeypatch.setitem(mockservice.STATS, "upstream_calls", 0)  # counters are process-wide
        idle, idle_url = serve(ACTIVE=False, NAME="idle", UPSTREAMS=[db_url + "/records"])
        try:
            assert get(idle_url + "/export")["records"] == []
            assert get(idle_url + "/stats")["upstream_calls"] == 0
        finally:
            idle.shutdown()
            idle.server_close()
    finally:
        db.shutdown()
        db.server_close()


def test_renderers_produce_expected_sections():
    rec = {"kind": "decision", "scenario": "s", "step": 0, "actor": "developer",
           "resource": "Service/x", "expect": "deny", "got": "deny", "latency_ms": 5.0}
    m = {"decisions": 1, "accuracy": 1.0, "tp": 1, "tn": 0, "fp": 0, "fn": 0, "precision": 1.0,
         "recall": 1.0, "path_checked": 1, "path_correct": 1, "messages_checked": 1,
         "messages_complete": 1}
    run = {"summary": {"metrics_vs_expected": m, "metrics_vs_truth": m, "agree_with_offline": 1,
                       "compared_with_offline": 1, "infrastructure_errors": 0},
           "records": [rec]}
    text = render_replay(run, run)
    assert "Live baseline" in text and "1/1" in text
    race = {"summary": {"concurrent_trials": 2, "concurrent_both_admitted": 2,
                        "concurrent_violation_present": 2, "sequential_trials": 1,
                        "sequential_both_admitted": 0, "sequential_violation_present": 0,
                        "audit_catches_every_combined_violation": True},
            "variant": "v", "webhook_env": {"PFW_SERIALIZE": "1"}}
    assert "variant `v`" in render_race(race) and "PFW_SERIALIZE" in render_race(race)
    mock = {"variants": [{"name": "n", "story": "s", "audit_violations": [], "enforcement": [],
                          "firewall_decision": "allow", "actual_records_at_public_service": 0,
                          "classification": "true negative"}]}
    assert "true negative" in render_mock(mock)


@pytest.mark.parametrize("path", ["deploy/31-bench-allow-webhook.yaml.tmpl",
                                  "deploy/demo/01-rbac.yaml"])
def test_new_deploy_files_exist(path):
    from pathlib import Path
    assert (Path(__file__).resolve().parents[1] / path).exists()


def test_audit_cli_accepts_cluster_mode_and_rejects_empty_invocation(capsys):
    from privacyfw.cli import main

    ns = build_parser().parse_args(["audit", "--cluster", "-n", "a", "-n", "b"])
    assert ns.cluster and ns.namespace == ["a", "b"] and ns.paths == []
    assert main(["audit"]) == 2
    assert "give manifest paths or --cluster" in capsys.readouterr().err


def test_failclosed_renderer_and_cli_registration():
    from privacyfw.livereport import render_failclosed

    text = render_failclosed({"checks": [{"name": "a", "ok": True, "detail": "x"},
                                         {"name": "b", "ok": False, "detail": "y"}],
                              "all_ok": False})
    assert "pass" in text and "**FAIL**" in text and "False" in text
    assert build_parser().parse_args(["live", "failclosed"]).live_command == "failclosed"
