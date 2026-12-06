"""RQ2 (performance) micro-benchmark - deliberately light.

Measures the webhook's own cost on synthetic namespaces of 10/50/100 Services, varying
graph density, path length and source count. Conditions (proposal section 6):

  allow-only  a handler that parses the AdmissionReview and allows it (transport floor)
  full        the complete firewall (normalize + graph + BFS + explanation)

"No webhook" needs a real kube-apiserver and is therefore NOT measured here; see
docs/PROGRESS.md for what remains to be measured on Kind. Latencies are in-process by
default (``transport="inproc"``, includes JSON encode/decode) or over loopback HTTP.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import platform
import random
import threading
import time
from collections.abc import Callable
from typing import Any, Optional

from . import builders as b
from .admission import AdmissionController, Config
from .server import make_server
from .state import InMemoryClusterState

NS = "bench"
PURPOSE = "medical"


def generate(
    n_services: int, density: int = 2, path_len: int = 5, sources: int = 1, seed: int = 7
) -> tuple[list[dict], dict]:
    """Deterministic synthetic namespace plus one incoming Deployment to admit.

    * ``n_services`` workloads, each exposed by its own Service.
    * A chain w0 -> s0 -> w1 -> s1 -> ... of ``path_len`` hops from the sensitive PVC(s) to
      a public Service, so BFS must follow a path of that length.
    * ``density`` random extra dependencies per remaining workload, so most of the graph is
      reachable (worst case for traversal).
    * Every public Service carries the matching purpose, so the result is always *allow* and
      the whole reachable graph is explored.
    """
    if n_services < 2:
        raise ValueError("n_services must be >= 2")
    path_len = max(1, min(path_len, n_services))
    rng = random.Random(seed)
    objs: list[dict] = []
    for i in range(sources):
        objs.append(b.pvc(f"src{i}", NS, sensitive=True, purpose=PURPOSE))
    public = {path_len - 1} | {j for j in range(n_services) if j % 10 == 9}
    for i in range(n_services):
        deps: list[str] = []
        if 1 <= i < path_len:
            deps = [f"s{i - 1}"]
        elif i >= path_len:
            deps = [f"s{rng.randrange(n_services)}" for _ in range(density)]
            deps = [d for d in dict.fromkeys(deps) if d != f"s{i}"]
        pvcs = [f"src{k}" for k in range(sources)] if i == 0 else []
        objs.append(b.deployment(f"w{i}", NS, pvcs=pvcs, depends_on=deps or None))
        if i in public:
            objs.append(
                b.service(f"s{i}", NS, type="LoadBalancer", selects=f"w{i}", purpose=PURPOSE)
            )
        else:
            objs.append(b.service(f"s{i}", NS, selects=f"w{i}"))
    incoming = b.deployment("incoming", NS, depends_on=["s0"])
    return objs, incoming


class _AllowOnly:
    """The 'allow-only webhook' condition."""

    def review(self, review: dict) -> dict:
        req = review["request"]
        return {
            "apiVersion": "admission.k8s.io/v1",
            "kind": "AdmissionReview",
            "response": {"uid": req.get("uid", ""), "allowed": True},
        }


def percentile(sorted_xs: list[float], p: float) -> float:
    """Nearest-rank percentile (p in [0, 100])."""
    if not sorted_xs:
        return float("nan")
    rank = math.ceil(p / 100.0 * len(sorted_xs))
    return sorted_xs[min(len(sorted_xs), max(1, rank)) - 1]


def _stats(xs: list[float]) -> dict[str, float]:
    s = sorted(xs)
    return {
        "n": len(s),
        "mean_ms": round(sum(s) / len(s), 4),
        "p50_ms": round(percentile(s, 50), 4),
        "p95_ms": round(percentile(s, 95), 4),
        "max_ms": round(s[-1], 4),
    }


def _inproc(controller: Any) -> Callable[[dict], dict]:
    def call(review: dict) -> dict:
        payload = json.loads(json.dumps(review))  # include (de)serialization cost
        return json.loads(json.dumps(controller.review(payload)))

    return call


class _Http:
    def __init__(self, controller: Any) -> None:
        self.server = make_server(controller, "127.0.0.1", 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)

    def __call__(self, review: dict) -> dict:
        self.conn.request(
            "POST", "/validate", json.dumps(review), {"Content-Type": "application/json"}
        )
        return json.loads(self.conn.getresponse().read())

    def close(self) -> None:
        self.conn.close()
        self.server.shutdown()
        self.server.server_close()


class _DelayedState:
    """Wraps a state with an artificial API-read delay to model API-server round trips."""

    def __init__(self, inner: InMemoryClusterState, delay_ms: float) -> None:
        self.inner, self.delay = inner, delay_ms / 1000.0

    def list_namespace(self, namespace: str) -> list[dict]:
        if self.delay:
            time.sleep(self.delay)
        return self.inner.list_namespace(namespace)


def measure(
    condition: str,
    objs: list[dict],
    incoming: dict,
    *,
    warmup: int,
    measured: int,
    runs: int,
    transport: str = "inproc",
    read_delay_ms: float = 0.0,
) -> dict[str, Any]:
    state = _DelayedState(InMemoryClusterState(objs), read_delay_ms)
    controller: Any = _AllowOnly() if condition == "allow-only" else AdmissionController(
        state, Config(exempt_namespaces=())
    )
    caller: Any
    http_client: Optional[_Http] = None
    if transport == "http":
        http_client = _Http(controller)
        caller = http_client
    else:
        caller = _inproc(controller)
    review = b.admission_review("CREATE", incoming, actor="developer")
    totals: list[float] = []
    per_run: list[dict[str, float]] = []
    try:
        for _ in range(runs):
            for _ in range(warmup):
                caller(review)
            samples: list[float] = []
            for _ in range(measured):
                t0 = time.perf_counter()
                out = caller(review)
                samples.append((time.perf_counter() - t0) * 1000.0)
                if not out["response"]["allowed"]:
                    raise RuntimeError("benchmark topology must be allowed; got a denial")
            totals.extend(samples)
            per_run.append(_stats(samples))
    finally:
        if http_client:
            http_client.close()
    result = _stats(totals)
    result["per_run_p95_ms"] = [r["p95_ms"] for r in per_run]
    return result


def grid(kind: str, sizes: list[int]) -> list[dict[str, int]]:
    base = {"density": 2, "path_len": 5, "sources": 1}
    if kind == "single":
        return [{"n_services": sizes[-1], **base}]
    if kind == "sizes":  # the base topology at each size (used by the live ablation)
        return [{"n_services": n, **base} for n in sizes]
    if kind == "full":
        return [
            {"n_services": n, "density": d, "path_len": p, "sources": s}
            for n in sizes
            for d in (1, 3)
            for p in (3, 10)
            for s in (1, 3)
        ]
    # "ofat": one factor at a time (default) - keeps the run light
    configs = [{"n_services": n, **base} for n in sizes]
    mid = sizes[len(sizes) // 2]
    configs += [{"n_services": mid, **{**base, "density": d}} for d in (1, 4)]
    configs += [{"n_services": mid, **{**base, "path_len": p}} for p in (3, 10)]
    configs += [{"n_services": mid, **{**base, "sources": s}} for s in (3, 5)]
    return configs


def run_benchmark(
    sizes: list[int],
    grid_kind: str = "ofat",
    warmup: int = 5,
    measured: int = 30,
    runs: int = 1,
    transport: str = "inproc",
    read_delay_ms: float = 0.0,
) -> dict[str, Any]:
    rows = []
    for cfg in grid(grid_kind, sizes):
        objs, incoming = generate(**cfg)
        allow = measure(
            "allow-only", objs, incoming, warmup=warmup, measured=measured, runs=runs,
            transport=transport,
        )
        full = measure(
            "full", objs, incoming, warmup=warmup, measured=measured, runs=runs,
            transport=transport, read_delay_ms=read_delay_ms,
        )
        rows.append(
            {
                **cfg,
                "objects": len(objs),
                "allow_only": allow,
                "full": full,
                "overhead_p95_ms": round(full["p95_ms"] - allow["p95_ms"], 4),
                "overhead_p50_ms": round(full["p50_ms"] - allow["p50_ms"], 4),
            }
        )
    return {
        "settings": {
            "grid": grid_kind,
            "warmup": warmup,
            "measured": measured,
            "runs": runs,
            "transport": transport,
            "read_delay_ms": read_delay_ms,
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
        },
        "rows": rows,
        "note": "No-webhook condition and real API-server read time need a Kind cluster "
        "(not measured here).",
    }


def render_markdown(result: dict[str, Any]) -> str:
    s = result["settings"]
    lines = [
        "# Benchmark report (generated by `pfw bench`)",
        "",
        f"Transport `{s['transport']}`, grid `{s['grid']}`, warm-up {s['warmup']}, measured "
        f"{s['measured']} per run, {s['runs']} run(s), simulated API read delay "
        f"{s['read_delay_ms']} ms. Python {result['environment']['python']}, "
        f"{result['environment']['platform']}.",
        "",
        "| services | density | path len | sources | objects | allow-only p95 (ms) "
        "| full p50 (ms) | full p95 (ms) | added p95 (ms) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in result["rows"]:
        lines.append(
            f"| {r['n_services']} | {r['density']} | {r['path_len']} | {r['sources']} "
            f"| {r['objects']} | {r['allow_only']['p95_ms']} | {r['full']['p50_ms']} "
            f"| {r['full']['p95_ms']} | {r['overhead_p95_ms']} |"
        )
    worst = max(result["rows"], key=lambda r: r["overhead_p95_ms"])
    lines += [
        "",
        f"Worst added p95 in this grid: **{worst['overhead_p95_ms']} ms** "
        f"({worst['n_services']} services). Provisional target: < 100 ms at 100 services.",
        "",
        f"_{result['note']}_",
        "",
    ]
    return "\n".join(lines)
