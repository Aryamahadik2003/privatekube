import json

import pytest

from helpers import apply_all, submit
from privacyfw import builders as b
from privacyfw.admission import AdmissionController, Config
from privacyfw.models import Code
from privacyfw.state import InMemoryClusterState


def sensitive_chain():
    return [
        b.pvc("patients", sensitive=True, purpose="medical"),
        b.deployment("db", pvcs=["patients"]),
        b.service("db", selects="db"),
    ]


# ---------------------------------------------------------------- protocol surface


def test_review_echoes_uid_and_shapes_the_v1_response(controller):
    review = b.admission_review("CREATE", b.pvc("logs"), actor="developer", uid="abc-123")
    out = controller.review(review)
    assert out["apiVersion"] == "admission.k8s.io/v1" and out["kind"] == "AdmissionReview"
    assert out["response"]["uid"] == "abc-123"
    assert out["response"]["allowed"] is True
    assert "status" not in out["response"]
    json.dumps(out)  # serializable


def test_denial_carries_403_and_the_explanation(controller, state):
    apply_all(controller, sensitive_chain())
    ads = b.service("ads", type="LoadBalancer", selects="db", purpose="advertising")
    out = controller.review(b.admission_review("CREATE", ads, actor="operator"))
    resp = out["response"]
    assert resp["allowed"] is False
    assert resp["status"]["code"] == 403 and resp["status"]["reason"] == "Forbidden"
    msg = resp["status"]["message"]
    for needle in ("demo/patients", "demo/ads", '"medical"', '"advertising"', "demo/db"):
        assert needle in msg


def test_non_admission_review_payload_raises_valueerror(controller):
    for bad in ({}, {"request": "x"}, [], "str"):
        with pytest.raises(ValueError):
            controller.review(bad)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r["request"].update(operation="DELETE"),
        lambda r: r["request"].update(operation="CONNECT"),
        lambda r: r["request"].update(subResource="status"),
        lambda r: r["request"]["kind"].update(kind="ConfigMap"),
        lambda r: r["request"]["kind"].update(group="example.com"),  # CRD named Service
        lambda r: r["request"].update(namespace="kube-system"),
        lambda r: r["request"].update(namespace="privacy-firewall"),
    ],
)
def test_out_of_scope_requests_are_allowed_without_reading_the_cluster(mutate):
    class Boom:
        def list_namespace(self, ns):
            raise AssertionError("must not read cluster state")

    c = AdmissionController(Boom())
    review = b.admission_review(
        "CREATE", b.service("ads", type="LoadBalancer", purpose="advertising"), actor="operator"
    )
    review["request"]["kind"] = {"group": "", "version": "v1", "kind": "Service"}
    mutate(review)
    assert c.review(review)["response"]["allowed"] is True


def test_delete_is_never_blocked(controller):
    apply_all(controller, sensitive_chain())
    review = b.admission_review("DELETE", b.pvc("patients"), old=b.pvc("patients"))
    review["request"]["object"] = None
    assert controller.review(review)["response"]["allowed"] is True


# ---------------------------------------------------------------- operator guard


def test_developer_cannot_add_change_or_remove_guarded_annotations(controller):
    d = submit(controller, b.pvc("p", sensitive=True, purpose="medical"), actor="developer")
    assert d.blocking and d.codes == [Code.UNAUTHORIZED_METADATA]
    submit(controller, b.pvc("p", sensitive=True, purpose="medical"), actor="operator")
    for tampered in (b.pvc("p"), b.pvc("p", sensitive=True, purpose="advertising"),
                     b.pvc("p", sensitive=False, purpose="medical")):
        d = submit(controller, tampered, actor="developer")
        assert d.codes == [Code.UNAUTHORIZED_METADATA], tampered


def test_developer_may_touch_pvc_without_changing_guarded_keys(controller):
    submit(controller, b.pvc("p", sensitive=True, purpose="medical"), actor="operator")
    same = b.pvc("p", sensitive=True, purpose="medical", annotations={"note": "x"})
    assert not submit(controller, same, actor="developer").blocking


def test_service_purpose_is_operator_only(controller):
    d = submit(controller, b.service("s", type="LoadBalancer", purpose="medical"), "developer")
    assert d.codes == [Code.UNAUTHORIZED_METADATA]


def test_custom_operator_group_and_user():
    state = InMemoryClusterState()
    c = AdmissionController(state, Config(operator_groups=("sec-team",), operator_users=("root",)))
    review = b.admission_review(
        "CREATE", b.pvc("p", sensitive=True, purpose="m"), actor="developer"
    )
    assert c.review(review)["response"]["allowed"] is False
    review["request"]["userInfo"]["groups"] = ["sec-team"]
    assert c.review(review)["response"]["allowed"] is True
    review["request"]["userInfo"] = {"username": "root", "groups": []}
    assert c.review(review)["response"]["allowed"] is True


# ---------------------------------------------------------------- policy semantics


def test_new_violation_is_denied_and_state_is_untouched(controller, state):
    apply_all(controller, sensitive_chain())
    before = len(state)
    d = submit(controller, b.service("ads", type="LoadBalancer", selects="db",
                                     purpose="advertising"))
    assert d.blocking and d.codes == [Code.PURPOSE_MISMATCH]
    assert len(state) == before


def test_preexisting_violations_do_not_block_unrelated_changes(controller, state):
    for o in [*sensitive_chain(),
              b.service("ads", type="LoadBalancer", selects="db", purpose="advertising")]:
        state.apply(o)  # simulates state that predates enforcement
    d = submit(controller, b.deployment("unrelated"))
    assert not d.blocking
    assert d.preexisting == 1 and any("pre-existing" in w for w in d.warnings)


def test_only_the_new_violation_is_reported_when_old_ones_exist(controller, state):
    for o in [*sensitive_chain(),
              b.service("ads", type="LoadBalancer", selects="db", purpose="advertising")]:
        state.apply(o)
    d = submit(controller, b.service("ads2", type="NodePort", selects="db", purpose="other"))
    assert d.blocking and [v.endpoint.name for v in d.violations] == ["ads2"]


def test_own_issues_block_but_other_resources_issues_do_not(controller, state):
    state.apply(b.deployment("legacy", pvcs=["missing"]))  # unresolved, pre-existing
    assert not submit(controller, b.pvc("logs"), actor="developer").blocking
    d = submit(controller, b.deployment("legacy", pvcs=["missing"]), actor="developer")
    assert d.codes == [Code.UNRESOLVED_PVC]  # touching it re-validates it


def test_invalid_own_metadata_rejected_before_any_api_read():
    class Boom:
        def list_namespace(self, ns):
            raise AssertionError("must reject without reading the cluster")

    c = AdmissionController(Boom())
    out = c.review(b.admission_review("CREATE", b.pvc("p", sensitive=True), actor="operator"))
    assert out["response"]["allowed"] is False
    assert Code.MISSING_PURPOSE in out["response"]["status"]["message"]


def test_generated_pod_must_carry_template_dependencies(controller):
    apply_all(controller, [b.service("db", selects="db"), b.deployment("db"),
                           b.deployment("backend", depends_on=["db"])])
    rogue = b.pod("backend-6d9-x1", labels={"app": "backend"}, owner_replicaset="backend-6d9")
    assert submit(controller, rogue, "developer").codes == [Code.GENERATED_POD_MISMATCH]
    ok = b.pod("backend-6d9-x1", labels={"app": "backend"}, owner_replicaset="backend-6d9",
               depends_on=["db"])
    assert not submit(controller, ok, "developer").blocking


def test_generated_pod_cannot_add_a_sensitive_pvc_mount(controller):
    apply_all(controller, [b.pvc("patients", sensitive=True, purpose="medical"),
                           b.deployment("backend")])
    pod = b.pod("backend-6d9-x1", labels={"app": "backend"},
                owner_replicaset="backend-6d9", pvcs=["patients"])
    decision = submit(controller, pod, "developer")
    assert Code.GENERATED_POD_TEMPLATE_MISMATCH in decision.codes
    assert "PVC mounts" in decision.message


def test_generated_pod_cannot_gain_a_public_service_selector_label(controller):
    apply_all(controller, [b.pvc("patients", sensitive=True, purpose="medical"),
                           b.deployment("backend", pvcs=["patients"]),
                           b.service("ads", type="LoadBalancer", selector={"exposed": "yes"},
                                     purpose="advertising")])
    pod = b.pod("backend-6d9-x1", labels={"app": "backend", "exposed": "yes",
                                          "pod-template-hash": "6d9"},
                owner_replicaset="backend-6d9", pvcs=["patients"])
    decision = submit(controller, pod, "developer")
    assert Code.GENERATED_POD_TEMPLATE_MISMATCH in decision.codes
    assert Code.PURPOSE_MISMATCH in decision.codes
    assert "routing labels" in decision.message


def test_generated_pod_may_have_kubernetes_pod_template_hash_label(controller):
    apply_all(controller, [b.deployment("backend")])
    pod = b.pod("backend-6d9-x1", labels={"app": "backend", "pod-template-hash": "6d9"},
                owner_replicaset="backend-6d9")
    assert not submit(controller, pod, "developer").blocking


def test_standalone_pod_is_evaluated_as_a_workload(controller):
    apply_all(controller, [
        b.pvc("p", sensitive=True, purpose="medical"),
        b.service("ads", type="LoadBalancer", selects="db", purpose="advertising"),
    ])
    d = submit(controller, b.pod("db", pvcs=["p"]), "developer")
    assert d.codes == [Code.PURPOSE_MISMATCH]


def test_namespaces_are_isolated(controller):
    apply_all(controller, [
        b.pvc("p", ns="a", sensitive=True, purpose="medical"),
        b.deployment("db", ns="a", pvcs=["p"]),
    ])
    other = b.service("ads", ns="b", type="LoadBalancer", selects="db", purpose="advertising")
    assert not submit(controller, other).blocking


# ---------------------------------------------------------------- modes, failure, stats


def test_audit_mode_allows_but_warns_and_flags_would_deny(state):
    c = AdmissionController(state, Config(mode="audit"))
    apply_all(c, sensitive_chain())
    out = c.review(b.admission_review(
        "CREATE", b.service("ads", type="LoadBalancer", selects="db", purpose="advertising"),
        actor="operator"))
    assert out["response"]["allowed"] is True
    assert any(w.startswith("[audit] would deny") for w in out["response"]["warnings"])
    assert c.stats.snapshot()["counts"]["audit_would_deny"] == 1


def test_internal_errors_fail_closed(state):
    class Broken:
        def list_namespace(self, ns):
            raise RuntimeError("api server on fire")

    c = AdmissionController(Broken())
    out = c.review(b.admission_review("CREATE", b.pvc("p"), actor="developer", uid="u1"))
    assert out["response"]["uid"] == "u1" and out["response"]["allowed"] is False
    assert Code.INTERNAL_ERROR in out["response"]["status"]["message"]
    assert c.stats.snapshot()["counts"]["errors"] == 1


def test_missing_object_is_denied(controller):
    review = b.admission_review("CREATE", b.pvc("p"))
    review["request"]["object"] = None
    assert controller.review(review)["response"]["allowed"] is False


def test_warnings_respect_apiserver_size_limits(controller, state):
    for i in range(10):
        state.apply(b.deployment(f"w{i}", pvcs=[f"missing-{i}"]))
    out = controller.review(b.admission_review("CREATE", b.pvc("x" * 40, purpose="medical")))
    warns = out["response"].get("warnings", [])
    assert len(warns) <= 5 and all(len(w) <= 250 for w in warns)


def test_baseline_analyzer_is_blind_to_dependencies():
    state = InMemoryClusterState()
    c = AdmissionController(state, Config(analyzer="baseline"))
    apply_all(c, [*sensitive_chain(),
                  b.service("ads", type="LoadBalancer", selects="backend", purpose="advertising")])
    assert not submit(c, b.deployment("backend", depends_on=["db"]), "developer").blocking


def test_config_validation():
    with pytest.raises(ValueError):
        Config(mode="yolo")
    with pytest.raises(ValueError):
        Config(analyzer="magic")


def test_stats_counts_and_percentiles(controller):
    for i in range(5):
        submit(controller, b.pvc(f"p{i}"), "developer")
    submit(controller, b.pvc("z", sensitive=True), "operator")  # denied
    controller.review(b.admission_review("DELETE", b.pvc("p0")))  # skipped
    snap = controller.stats.snapshot()
    assert snap["counts"]["allowed"] == 5 and snap["counts"]["denied"] == 1
    assert snap["counts"]["skipped"] == 1
    assert snap["p50_ms"] is not None and snap["p95_ms"] >= snap["p50_ms"]
