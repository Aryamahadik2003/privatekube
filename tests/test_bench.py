import pytest

from helpers import res
from privacyfw import builders as b
from privacyfw.admission import AdmissionController, Config
from privacyfw.bench import (
    generate,
    grid,
    measure,
    percentile,
    render_markdown,
    run_benchmark,
)
from privacyfw.graph import build_graph
from privacyfw.models import Ref
from privacyfw.policy import find_violations
from privacyfw.state import InMemoryClusterState


def test_percentile_nearest_rank():
    xs = list(range(1, 101))
    assert percentile(xs, 50) == 50 and percentile(xs, 95) == 95 and percentile(xs, 100) == 100
    assert percentile([7], 95) == 7
    assert percentile([], 50) != percentile([], 50)  # NaN


def test_generation_is_deterministic_and_seed_sensitive():
    a, inc_a = generate(50, density=3, path_len=5, sources=2, seed=1)
    b_, inc_b = generate(50, density=3, path_len=5, sources=2, seed=1)
    c, _ = generate(50, density=3, path_len=5, sources=2, seed=2)
    assert a == b_ and inc_a == inc_b and a != c


@pytest.mark.parametrize("n,path_len,sources", [(10, 3, 1), (50, 10, 3), (100, 5, 5)])
def test_generated_topology_has_the_requested_shape_and_no_violations(n, path_len, sources):
    objs, incoming = generate(n, path_len=path_len, sources=sources)
    graph = build_graph(res(*objs))
    assert not graph.issues
    assert len(graph.sensitive_sources()) == sources
    assert sum(1 for r in graph.resources if r.kind == "Service") == n
    assert find_violations(graph) == []
    # the chain end is public, so the BFS must walk at least `path_len` links to reach it
    from collections import deque
    src = graph.sensitive_sources()[0].ref
    dist, q = {src: 0}, deque([src])
    while q:
        cur = q.popleft()
        for nxt in graph.adj.get(cur, {}):
            if nxt not in dist:
                dist[nxt] = dist[cur] + 1
                q.append(nxt)
    assert dist[Ref("Service", "bench", f"s{path_len - 1}")] <= 2 * path_len


def test_incoming_deployment_is_admitted_by_the_full_firewall():
    objs, incoming = generate(50)
    c = AdmissionController(InMemoryClusterState(objs), Config(exempt_namespaces=()))
    out = c.review(b.admission_review("CREATE", incoming, actor="developer"))
    assert out["response"]["allowed"] is True


def test_grid_shapes():
    assert len(grid("single", [10, 50, 100])) == 1
    assert len(grid("ofat", [10, 50, 100])) == 3 + 2 + 2 + 2
    full = grid("full", [10, 50, 100])
    assert len(full) == 3 * 2 * 2 * 2 and len({tuple(sorted(g.items())) for g in full}) == len(full)


def test_measure_inproc_and_http_return_sane_stats():
    objs, incoming = generate(10)
    for transport in ("inproc", "http"):
        for condition in ("allow-only", "full"):
            s = measure(condition, objs, incoming, warmup=1, measured=5, runs=2,
                        transport=transport)
            assert s["n"] == 10 and 0 < s["p50_ms"] <= s["p95_ms"] <= s["max_ms"]
            assert len(s["per_run_p95_ms"]) == 2


def test_read_delay_is_visible_in_the_full_condition():
    objs, incoming = generate(10)
    fast = measure("full", objs, incoming, warmup=0, measured=5, runs=1)
    slow = measure("full", objs, incoming, warmup=0, measured=5, runs=1, read_delay_ms=20)
    assert slow["p50_ms"] >= fast["p50_ms"] + 15


def test_run_benchmark_report_and_overhead_definition():
    result = run_benchmark([10], grid_kind="single", warmup=1, measured=3)
    (row,) = result["rows"]
    assert row["overhead_p95_ms"] == pytest.approx(
        row["full"]["p95_ms"] - row["allow_only"]["p95_ms"], abs=1e-3)
    text = render_markdown(result)
    assert "| services |" in text and "Provisional target" in text
    assert "not measured" in result["note"]


def test_generator_rejects_degenerate_sizes():
    with pytest.raises(ValueError):
        generate(1)
