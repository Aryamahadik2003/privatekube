import pytest

from helpers import res
from privacyfw import builders as b
from privacyfw.graph import build_graph, generated_owner
from privacyfw.models import Code, Ref
from privacyfw.policy import find_violations

PVC = "PersistentVolumeClaim"


def R(kind, name, ns="demo"):
    return Ref({"pvc": PVC, "deploy": "Deployment", "svc": "Service", "pod": "Pod"}[kind], ns, name)


# ---------------------------------------------------------------------------- edges


def test_pvc_to_workload_edge_is_one_directional():
    g = build_graph(res(b.pvc("p"), b.deployment("db", pvcs=["p"])))
    assert R("deploy", "db") in g.adj[R("pvc", "p")]
    assert R("pvc", "p") not in g.adj.get(R("deploy", "db"), {})


def test_selector_edges_are_bidirectional_and_subset_matching():
    g = build_graph(res(
        b.deployment("web", labels={"app": "web", "tier": "fe"}),
        b.service("s", selector={"app": "web"}),
    ))
    assert R("deploy", "web") in g.adj[R("svc", "s")]
    assert R("svc", "s") in g.adj[R("deploy", "web")]


def test_selector_must_match_every_label_and_same_namespace():
    g = build_graph(res(
        b.deployment("web", labels={"app": "web"}),
        b.service("needs-both", selector={"app": "web", "tier": "fe"}),
        b.deployment("web", ns="other", labels={"app": "web"}),
        b.service("s", selector={"app": "web"}),
    ))
    assert g.adj.get(R("svc", "needs-both"), {}) == {}
    assert set(g.adj[R("svc", "s")]) == {R("deploy", "web")}  # not other/web


def test_selectorless_service_has_no_edges():
    g = build_graph(res(b.deployment("web"), b.service("s", selector={})))
    assert g.adj.get(R("svc", "s"), {}) == {}


def test_dependency_edges_are_bidirectional_and_baseline_ignores_them():
    objs = [b.service("db", selects="db"), b.deployment("api", depends_on=["db"])]
    full = build_graph(res(*objs))
    assert R("svc", "db") in full.adj[R("deploy", "api")]
    assert R("deploy", "api") in full.adj[R("svc", "db")]
    base = build_graph(res(*objs), include_dependencies=False)
    assert base.adj.get(R("deploy", "api"), {}) == {}


def test_unresolved_references_are_issues_not_silent_drops():
    g = build_graph(res(b.deployment("api", pvcs=["nope"], depends_on=["ghost"])))
    assert {i.code for i in g.issues} == {Code.UNRESOLVED_PVC, Code.UNRESOLVED_SERVICE}


def test_cross_namespace_dependency_is_an_issue_and_makes_no_edge():
    g = build_graph(res(b.service("db", ns="other", selects="db"),
                        b.deployment("api", depends_on_raw="other/db")))
    assert [i.code for i in g.issues] == [Code.CROSS_NAMESPACE]
    assert g.adj.get(R("deploy", "api"), {}) == {}


def test_baseline_filters_dependency_only_issues():
    g = build_graph(res(b.deployment("api", depends_on=["ghost"])), include_dependencies=False)
    assert g.issues == []


def test_terminal_pods_and_generated_pods_are_folded_away():
    dep = b.deployment("backend", depends_on=["db"])
    gen = b.pod("backend-abc12-xyz", labels={"app": "backend"},
                owner_replicaset="backend-abc12", depends_on=["db"])
    done = b.pod("job-pod", phase="Succeeded")
    g = build_graph(res(b.service("db", selects="db"), dep, gen, done))
    assert R("pod", "backend-abc12-xyz") in g.represented
    assert R("pod", "job-pod") in g.represented
    assert R("pod", "backend-abc12-xyz") not in g.resources


def test_pod_owned_by_unknown_replicaset_stays_a_workload():
    gen = b.pod("orphan-xyz", owner_replicaset="orphan-abc12")
    g = build_graph(res(gen))
    assert R("pod", "orphan-xyz") in g.resources


def test_generated_owner_requires_matching_deployment():
    pod = res(b.pod("x-1", owner_replicaset="web-7c9d"))[0]
    assert generated_owner(pod, {R("deploy", "web")}) == R("deploy", "web")
    assert generated_owner(pod, set()) is None
    standalone = res(b.pod("x-2"))[0]
    assert generated_owner(standalone, {R("deploy", "web")}) is None


def test_divergent_generated_pod_remains_visible_to_audit_graph():
    g = build_graph(res(
        b.pvc("patients", sensitive=True, purpose="medical"),
        b.deployment("backend"),
        b.pod("backend-abc12-x", labels={"app": "backend", "exposed": "yes"},
              owner_replicaset="backend-abc12", pvcs=["patients"]),
        b.service("ads", type="LoadBalancer", selector={"exposed": "yes"},
                  purpose="advertising"),
    ))
    assert R("pod", "backend-abc12-x") in g.resources
    assert Code.GENERATED_POD_TEMPLATE_MISMATCH in {issue.code for issue in g.issues}
    (violation,) = find_violations(g)
    assert violation.path == (R("pvc", "patients"), R("pod", "backend-abc12-x"),
                              R("svc", "ads"))


def test_pod_template_hash_selector_keeps_generated_pod_in_graph():
    g = build_graph(res(
        b.pvc("patients", sensitive=True, purpose="medical"),
        b.deployment("backend", pvcs=["patients"]),
        b.pod("backend-abc12-x", labels={"app": "backend", "pod-template-hash": "abc12"},
              owner_replicaset="backend-abc12", pvcs=["patients"]),
        b.service("ads", type="LoadBalancer", selector={"pod-template-hash": "abc12"},
                  purpose="advertising"),
    ))
    assert R("pod", "backend-abc12-x") in g.resources
    assert not g.issues
    assert any(v.endpoint == R("svc", "ads") for v in find_violations(g))


# ---------------------------------------------------------------------------- policy


def chain(public_purpose="medical", extra=()):
    return res(
        b.pvc("patients", sensitive=True, purpose="medical"),
        b.deployment("db", pvcs=["patients"]),
        b.service("db", selects="db"),
        b.deployment("backend", depends_on=["db"]),
        b.service("portal", type="LoadBalancer", selects="backend", purpose=public_purpose),
        *res(*extra),
    )


def test_matching_purposes_have_no_violation():
    assert find_violations(build_graph(chain("medical"))) == []


def test_transitive_mismatch_reports_shortest_path_with_edge_labels():
    (v,) = find_violations(build_graph(chain("advertising")))
    assert v.source == R("pvc", "patients") and v.endpoint == R("svc", "portal")
    assert [n.short for n in v.path] == [
        "pvc/patients", "deploy/db", "svc/db", "deploy/backend", "svc/portal"
    ]
    assert v.edge_labels == ("mounted by", "selected by", "is depended on by", "selected by")
    assert v.hops == 4 and v.code == Code.PURPOSE_MISMATCH


def test_missing_endpoint_purpose_is_its_own_code():
    graph = build_graph(res(
        b.pvc("p", sensitive=True, purpose="medical"),
        b.deployment("db", pvcs=["p"]),
        b.service("portal", type="NodePort", selects="db"),
    ))
    (v,) = find_violations(graph)
    assert v.code == Code.MISSING_ENDPOINT_PURPOSE and v.endpoint_purpose is None


def test_non_public_services_are_never_endpoints():
    graph = build_graph(res(
        b.pvc("p", sensitive=True, purpose="medical"),
        b.deployment("db", pvcs=["p"]),
        b.service("internal", selects="db", purpose="advertising"),
        b.service("ext", type="ExternalName", selects="db", purpose="advertising"),
    ))
    assert find_violations(graph) == []


def test_cycles_terminate_and_still_find_the_violation():
    graph = build_graph(res(
        b.service("a", selects="a"), b.service("b", selects="b"),
        b.pvc("p", sensitive=True, purpose="medical"),
        b.deployment("a", pvcs=["p"], depends_on=["b"]),
        b.deployment("b", depends_on=["a"]),
        b.service("portal", type="LoadBalancer", selects="b", purpose="advertising"),
    ))
    (v,) = find_violations(graph)
    assert v.path[0] == R("pvc", "p") and v.path[-1] == R("svc", "portal")


def test_multiple_sources_each_checked_against_the_endpoint():
    graph = build_graph(res(
        b.pvc("patients", sensitive=True, purpose="medical"),
        b.pvc("payments", sensitive=True, purpose="financial"),
        b.deployment("db", pvcs=["patients", "payments"]),
        b.service("portal", type="LoadBalancer", selects="db", purpose="medical"),
    ))
    (v,) = find_violations(graph)
    assert v.source == R("pvc", "payments")


def test_one_violation_per_source_endpoint_pair_even_with_many_paths():
    graph = build_graph(res(
        b.pvc("p", sensitive=True, purpose="medical"),
        b.deployment("a", pvcs=["p"]), b.deployment("b", pvcs=["p"]),
        b.service("portal", type="LoadBalancer", selector={"app": "a"}, purpose="x"),
    ))
    assert len(find_violations(graph)) == 1


def test_sensitive_source_without_valid_purpose_matches_nothing():
    # fail closed: pre-existing PVC with sensitive=true but no purpose
    graph = build_graph(res(
        b.pvc("p", sensitive=True),
        b.deployment("db", pvcs=["p"]),
        b.service("portal", type="LoadBalancer", selects="db"),  # also no purpose
    ))
    (v,) = find_violations(graph)
    assert v.source_purpose is None


def test_max_depth_models_the_baseline_two_hop_reach():
    graph = build_graph(chain("advertising"))
    assert find_violations(graph, max_depth=2) == []
    assert len(find_violations(graph, max_depth=4)) == 1


def test_results_are_deterministic_across_input_order():
    objs = [
        b.pvc("p", sensitive=True, purpose="m"),
        b.deployment("a", pvcs=["p"], depends_on=["s2", "s1"]),
        b.service("s1", selects="a"), b.service("s2", selects="a"),
        b.deployment("z"), b.service("pub", type="LoadBalancer", selects="a", purpose="x"),
    ]
    first = find_violations(build_graph(res(*objs)))
    second = find_violations(build_graph(res(*reversed(objs))))
    assert first == second


@pytest.mark.parametrize("n", [10, 100])
def test_large_chain_is_handled(n):
    objs = [b.pvc("p", sensitive=True, purpose="m"), b.deployment("w0", pvcs=["p"]),
            b.service("s0", selects="w0")]
    for i in range(1, n):
        objs += [b.deployment(f"w{i}", depends_on=[f"s{i-1}"]), b.service(f"s{i}", selects=f"w{i}")]
    objs.append(b.service("pub", type="LoadBalancer", selects=f"w{n-1}", purpose="other"))
    (v,) = find_violations(build_graph(res(*objs)))
    # pvc->w0, then (w_k-1 -> s_k-1 -> w_k) twice per extra link, then w_last -> pub
    assert v.hops == 2 * n


def test_label_index_matches_the_naive_selector_semantics():
    """The inverted-index fast path must equal 'every selector pair is a subset of the pod
    labels' on random inputs (guards the performance optimization)."""
    import random

    rng = random.Random(1234)
    keys, vals = ["app", "tier", "env", "team"], ["a", "b", "c"]
    for _ in range(40):
        ns_list = ["n1", "n2"]
        workloads = [
            b.deployment(f"w{i}", ns=rng.choice(ns_list),
                         labels={k: rng.choice(vals) for k in rng.sample(keys, rng.randint(0, 4))})
            for i in range(rng.randint(1, 12))
        ]
        services = [
            b.service(f"s{i}", ns=rng.choice(ns_list),
                      selector={k: rng.choice(vals) for k in rng.sample(keys, rng.randint(0, 3))})
            for i in range(rng.randint(1, 8))
        ]
        # workloads with no labels are valid Deployments only if the template has labels;
        # builders emit an empty label map, which is fine for matching purposes
        graph = build_graph(res(*workloads, *services))
        expected = set()
        for s in services:
            sel = s["spec"]["selector"]
            if not sel:
                continue
            for w in workloads:
                labels = w["spec"]["template"]["metadata"]["labels"]
                if (w["metadata"]["namespace"] == s["metadata"]["namespace"]
                        and all(labels.get(k) == v for k, v in sel.items())):
                    expected.add((s["metadata"]["name"], w["metadata"]["name"]))
        actual = {
            (a.name, z.name)
            for a, nbrs in graph.adj.items() if a.kind == "Service"
            for z in nbrs if z.kind == "Deployment"
        }
        assert actual == expected
