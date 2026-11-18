from privacyfw import builders as b
from privacyfw.models import (
    Code,
    PVCResource,
    Ref,
    ServiceResource,
    Workload,
)
from privacyfw.normalize import normalize


def codes(resource):
    return [i.code for i in resource.issues]


def test_unsupported_kinds_and_garbage_return_none():
    assert normalize({"kind": "ConfigMap", "metadata": {"name": "x"}}) is None
    assert normalize("nope") is None
    assert normalize({}) is None


def test_pvc_sensitive_with_purpose():
    r = normalize(b.pvc("p", sensitive=True, purpose="medical"))
    assert isinstance(r, PVCResource)
    assert (r.sensitive, r.purpose, r.issues) == (True, "medical", [])
    assert r.ref == Ref("PersistentVolumeClaim", "demo", "p")


def test_pvc_sensitive_without_purpose_is_an_issue():
    assert codes(normalize(b.pvc("p", sensitive=True))) == [Code.MISSING_PURPOSE]


def test_pvc_purpose_without_sensitive_only_warns():
    r = normalize(b.pvc("p", purpose="medical"))
    assert r.issues == [] and r.sensitive is False and r.warnings


def test_pvc_unquoted_yaml_bool_is_flagged_not_trusted():
    obj = b.pvc("p", purpose="medical")
    obj["metadata"].setdefault("annotations", {})["privacy.example.org/sensitive"] = True
    r = normalize(obj)
    assert codes(r) == [Code.INVALID_SENSITIVE]
    assert r.sensitive is False


def test_service_defaults_and_public_types():
    clusterip = normalize({"kind": "Service", "metadata": {"name": "s"}, "spec": {}})
    assert isinstance(clusterip, ServiceResource)
    assert clusterip.service_type == "ClusterIP" and not clusterip.is_public
    for t, public in (("LoadBalancer", True), ("NodePort", True), ("ExternalName", False)):
        assert normalize(b.service("s", type=t)).is_public is public


def test_service_invalid_purpose_is_an_issue():
    assert codes(normalize(b.service("s", purpose="a,b"))) == [Code.INVALID_PURPOSE]


def test_deployment_reads_pod_template_not_object_metadata():
    r = normalize(b.deployment("web", labels={"app": "web", "tier": "fe"}, pvcs=["d"],
                               depends_on=["db", "other-ns-ok"]))
    assert isinstance(r, Workload)
    assert r.pod_labels == {"app": "web", "tier": "fe"}
    assert r.pvc_claims == ["d"]
    assert r.depends_on == [("demo", "db"), ("demo", "other-ns-ok")]


def test_deployment_depends_on_on_object_metadata_is_misplaced():
    r = normalize(
        b.deployment("web", meta_annotations={"privacy.example.org/depends-on": "demo/db"})
    )
    assert codes(r) == [Code.MISPLACED_DEPENDENCY]


def test_deployment_same_annotation_on_both_levels_is_fine():
    r = normalize(b.deployment(
        "web", depends_on=["db"],
        meta_annotations={"privacy.example.org/depends-on": "demo/db"}))
    assert r.issues == []


def test_pod_uses_own_metadata_owner_and_phase():
    r = normalize(b.pod("p-1", depends_on=["db"], owner_replicaset="p-abc", phase="Succeeded"))
    assert r.depends_on == [("demo", "db")]
    assert r.controller_owner == ("ReplicaSet", "p-abc")
    assert r.terminal is True


def test_malformed_dependency_becomes_issue_on_workload():
    r = normalize(b.deployment("web", depends_on_raw="a,,b"))
    assert Code.MALFORMED_DEPENDENCY in codes(r)


def test_generate_name_and_request_name_fallbacks():
    pod = {"kind": "Pod", "metadata": {"generateName": "web-"}, "spec": {}}
    assert normalize(pod, "ns").ref == Ref("Pod", "ns", "web-<generated>")
    assert normalize({"kind": "Pod", "metadata": {}, "spec": {}}, "ns", "named").ref.name == "named"


def test_garbage_fields_never_raise():
    weird = {"kind": "Deployment", "metadata": "x", "spec": {"template": ["no"]}}
    r = normalize(weird, "ns")
    assert isinstance(r, Workload)
    assert Code.MALFORMED_OBJECT in codes(r)
    svc = {"kind": "Service", "metadata": {"name": "s"}, "spec": {"selector": 5}}
    assert normalize(svc).selector == {}
