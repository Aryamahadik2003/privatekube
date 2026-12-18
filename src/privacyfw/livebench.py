"""RQ2 on a real cluster (proposal section 6): latency added by the webhook.

Three conditions, measured from the client of the kube-apiserver, on the same live namespace:

  none        the namespace is not selected by any webhook (apiserver floor)
  allow-only  a webhook that parses the AdmissionReview and allows it (TLS + Service + JSON floor)
  full        the complete firewall (reads the namespace through the API, builds the graph, BFS)

The probe is a *server-side dry-run* CREATE of one Deployment that depends on the head of the
longest chain, so every request walks the real graph but nothing is persisted. Each run
interleaves the conditions (rotating the order) so slow drift hits all of them equally; before
measuring a condition we send a canary request (a violating public Service) and check that the
expected webhook really answered (denied under `full`, admitted otherwise).

Per configuration: 20 warm-up + 100 measured requests per condition per run, 3 runs (defaults,
as in the proposal). Webhook-side timings (api_read_ms / analysis_ms / total_ms) are collected
from the structured admission log for the same requests.
"""

from __future__ import annotations

import os
import platform
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

from . import builders as b
from .bench import NS as GEN_NS
from .bench import _stats, generate, grid, percentile
from .livekube import (
    BENCH_LABEL,
    ENFORCE_LABEL,
    KubeClient,
    LiveError,
    harden_for_fast_teardown,
    kubectl,
    retarget,
    rfc3339_now,
    set_webhook_env,
    webhook_env,
    webhook_logs,
)

CONDITIONS = ("none", "allow-only", "full")
LABELS: dict[str, dict[str, Optional[str]]] = {
    "none": {ENFORCE_LABEL: None, BENCH_LABEL: "none"},
    "allow-only": {ENFORCE_LABEL: None, BENCH_LABEL: "allow-only"},
    "full": {ENFORCE_LABEL: "true", BENCH_LABEL: "none"},
}


def _container_runtime_info() -> str:
    runtime = os.environ.get("PFW_CONTAINER_RUNTIME")
    if not runtime:
        runtime = "podman" if os.environ.get("KIND_EXPERIMENTAL_PROVIDER") == "podman" else "docker"
    if runtime not in ("docker", "podman"):
        return f"{runtime} (unrecognized runtime)"
    fmt = "CPUs={{.Host.CPUs}}" if runtime == "podman" else "CPUs={{.NCPU}} Mem={{.MemTotal}}"
    try:
        result = subprocess.run([runtime, "info", "--format", fmt], capture_output=True,
                                text=True, check=False)
    except FileNotFoundError:
        return f"{runtime} (unavailable)"
    if result.returncode == 0:
        return f"{runtime} {result.stdout.strip()}"
    return f"{runtime} (unavailable)"


def _tag(cfg: dict[str, int]) -> str:
    return f"n{cfg['n_services']}-d{cfg['density']}-p{cfg['path_len']}-s{cfg['sources']}"


def ensure_bench_webhook(certs_dir: str | Path, extra_env: dict[str, Optional[str]],
                         context: str) -> dict[str, str]:
    """Install the allow-only webhook configuration and enable POST /allow on the webhook."""
    cfg = Path(certs_dir) / "31-bench-allow-webhook.yaml"
    if not cfg.exists():
        raise LiveError(f"{cfg} missing; run scripts/gen_certs.sh (and `make kind-up`) first")
    kubectl("apply", "-f", str(cfg), context=context)
    want: dict[str, Optional[str]] = {"PFW_BENCH_ENDPOINTS": "1", **extra_env}
    have = webhook_env(context)
    if any((v is None and k in have) or (v is not None and have.get(k) != v)
           for k, v in want.items()):
        set_webhook_env(want, context)
    return webhook_env(context)


def _setup_namespace(kc: KubeClient, ns: str, cfg: dict[str, int], log: Callable[[str], None]
                     ) -> tuple[int, dict]:
    objs, incoming = generate(**cfg)
    objs = [harden_for_fast_teardown(retarget(o, GEN_NS, ns)) for o in objs]
    incoming = retarget(incoming, GEN_NS, ns)
    kc.ensure_namespace(ns, {BENCH_LABEL: "none"})
    order = {"PersistentVolumeClaim": 0, "Service": 1, "Deployment": 2}
    objs.sort(key=lambda o: order[o["kind"]])

    def create(obj: dict) -> None:
        r = kc.request("POST", kc.collection(obj["kind"], ns), obj)
        if r.status not in (200, 201):
            raise LiveError(f"setup {obj['kind']}/{obj['metadata']['name']}: HTTP {r.status} "
                            f"{r.message}")

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(create, objs))
    n_workloads = sum(1 for o in objs if o["kind"] == "Deployment")
    if not kc.wait_for_all_pods_running(ns, n_workloads, timeout=300):
        raise LiveError(f"{ns}: {n_workloads} pods did not become Running in time")
    time.sleep(3.0)  # let the scheduler/kubelet churn settle before timing anything
    log(f"    namespace {ns}: {len(objs)} objects, {n_workloads} pods running")
    return n_workloads, incoming


def _switch(kc: KubeClient, ns: str, cond: str, canary: dict) -> None:
    """Select the condition for this namespace and prove the right webhook is answering."""
    kc.patch_namespace_labels(ns, LABELS[cond])
    expect = 403 if cond == "full" else 201
    path = kc.collection("Service", ns)
    for _ in range(40):
        r = kc.request("POST", path, canary, params={"dryRun": "All"})
        if r.status == expect:
            return
        time.sleep(0.25)
    raise LiveError(f"{ns}: condition {cond!r} not effective (canary answered HTTP {r.status})")


def _measure(kc: KubeClient, ns: str, incoming: dict, warmup: int, measured: int) -> list[float]:
    path = kc.collection("Deployment", ns)
    samples: list[float] = []
    for i in range(warmup + measured):
        r = kc.request("POST", path, incoming, params={"dryRun": "All"})
        if r.status != 201:
            raise LiveError(f"{ns}: probe was not admitted: HTTP {r.status} {r.message[:200]}")
        if i >= warmup:
            samples.append(r.ms)
    return samples


def _webhook_side(events: list[dict], ns: str, runs: int, warmup: int, measured: int) -> dict:
    mine = [e for e in events if e.get("resource") == f"Deployment/{ns}/incoming"
            and "api_read_ms" in e]
    per_run = warmup + measured
    if len(mine) == runs * per_run:  # drop each run's warm-up requests
        mine = [e for i, e in enumerate(mine) if i % per_run >= warmup]
    if not mine:
        return {}
    return {
        key: _stats([float(e[key]) for e in mine])
        for key in ("api_read_ms", "analysis_ms", "total_ms")
    }


def measure_config(kc: KubeClient, cfg: dict[str, int], *, warmup: int, measured: int,
                   runs: int, run_id: str, context: str, log: Callable[[str], None]) -> dict:
    ns = f"bench-{_tag(cfg)}-{run_id}"
    log(f"  config {_tag(cfg)}")
    n_pods, incoming = _setup_namespace(kc, ns, cfg, log)
    canary = b.service("canary", ns, type="LoadBalancer", selects="w0", purpose="advertising")
    since = rfc3339_now()
    samples: dict[str, list[float]] = {c: [] for c in CONDITIONS}
    per_run: dict[str, list[dict]] = {c: [] for c in CONDITIONS}
    try:
        for run in range(runs):
            order = list(CONDITIONS[run % 3:] + CONDITIONS[: run % 3])  # rotate each run
            for cond in order:
                _switch(kc, ns, cond, canary)
                got = _measure(kc, ns, incoming, warmup, measured)
                samples[cond] += got
                per_run[cond].append(_stats(got))
            log(f"    run {run + 1}/{runs} done (order {order})")
        _switch(kc, ns, "full", canary)  # leave in the enforced state, also warms the log
        events = webhook_logs(since, context)
    finally:
        kc.delete_namespace(ns)
    stats = {c: _stats(samples[c]) for c in CONDITIONS}
    for c in CONDITIONS:
        stats[c]["per_run_p95_ms"] = [r["p95_ms"] for r in per_run[c]]
    row = {
        **cfg, "pods": n_pods, "namespace": ns, "conditions": stats,
        "added_p50_ms": round(stats["full"]["p50_ms"] - stats["none"]["p50_ms"], 3),
        "added_p95_ms": round(stats["full"]["p95_ms"] - stats["none"]["p95_ms"], 3),
        "transport_p95_ms": round(stats["allow-only"]["p95_ms"] - stats["none"]["p95_ms"], 3),
        "analysis_p95_ms": round(stats["full"]["p95_ms"] - stats["allow-only"]["p95_ms"], 3),
        "webhook_side": _webhook_side(events, ns, runs, warmup, measured),
    }
    log(f"    p95 none={stats['none']['p95_ms']:.1f} allow-only={stats['allow-only']['p95_ms']:.1f}"
        f" full={stats['full']['p95_ms']:.1f}  -> added p95 {row['added_p95_ms']:.1f} ms")
    return row


def run_live_bench(
    kc: KubeClient,
    *,
    sizes: list[int],
    grid_kind: str = "ofat",
    warmup: int = 20,
    measured: int = 100,
    runs: int = 3,
    variant: str = "default",
    env: Optional[dict[str, Optional[str]]] = None,
    certs_dir: str | Path = "deploy/certs",
    context: str = "kind-pfw",
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    applied_env = ensure_bench_webhook(certs_dir, env or {}, context)
    log(f"webhook env: {applied_env}")
    run_id = time.strftime("%H%M%S")
    rows = []
    for cfg in grid(grid_kind, sizes):
        rows.append(measure_config(kc, cfg, warmup=warmup, measured=measured, runs=runs,
                                   run_id=run_id, context=context, log=log))
    nodes = kubectl("get", "nodes", "-o",
                    "jsonpath={.items[0].status.nodeInfo.kubeletVersion} "
                    "{.items[0].status.nodeInfo.osImage} {.items[0].status.nodeInfo.architecture} "
                    "cpus={.items[0].status.capacity.cpu} mem={.items[0].status.capacity.memory}",
                    context=context).strip()
    image = kubectl("-n", "privacy-firewall", "get", "deploy/pfw-webhook", "-o",
                    "jsonpath={.spec.template.spec.containers[0].image}", context=context)
    worst = max(rows, key=lambda r: r["added_p95_ms"])
    return {
        "variant": variant,
        "settings": {"grid": grid_kind, "sizes": sizes, "warmup": warmup, "measured": measured,
                     "runs": runs, "probe": "server-side dry-run CREATE of one Deployment"},
        "environment": {
            "apiserver": kc.apiserver_version(), "node": nodes, "webhook_image": image,
            "webhook_env": applied_env, "client_python": platform.python_version(),
            "client_platform": platform.platform(),
            "container_runtime": _container_runtime_info(),
            "date": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        "rows": rows,
        "worst_added_p95_ms": worst["added_p95_ms"],
        "worst_config": {k: worst[k] for k in ("n_services", "density", "path_len", "sources")},
    }


def render_markdown(result: dict[str, Any]) -> str:
    s, env = result["settings"], result["environment"]
    lines = [
        f"# Live RQ2 benchmark - variant `{result['variant']}` (generated by `pfw live bench`)",
        "",
        f"Real cluster: {env['apiserver']} ({env['node']}); "
        f"{env.get('container_runtime', env.get('docker', 'runtime unknown'))}. Probe: "
        f"{s['probe']}. {s['warmup']} warm-up + {s['measured']} measured requests per condition "
        f"per run, {s['runs']} runs, conditions interleaved. Webhook env: `{env['webhook_env']}`.",
        "",
        "| services | density | path | sources | pods | none p95 | allow-only p95 | full p50 "
        "| full p95 | added p50 | **added p95** | transport p95 | analysis p95 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in result["rows"]:
        c = r["conditions"]
        lines.append(
            f"| {r['n_services']} | {r['density']} | {r['path_len']} | {r['sources']} "
            f"| {r['pods']} | {c['none']['p95_ms']:.1f} | {c['allow-only']['p95_ms']:.1f} "
            f"| {c['full']['p50_ms']:.1f} | {c['full']['p95_ms']:.1f} | {r['added_p50_ms']:.1f} "
            f"| **{r['added_p95_ms']:.1f}** | {r['transport_p95_ms']:.1f} "
            f"| {r['analysis_p95_ms']:.1f} |"
        )
    lines += ["", "All values in ms. *added* = full - none; *transport* = allow-only - none; "
              "*analysis* = full - allow-only.", ""]
    ws = [r for r in result["rows"] if r.get("webhook_side")]
    if ws:
        lines += ["Webhook-side timing for the same requests (structured log, p95 ms):", "",
                  "| services | api_read | analysis | total |", "|---|---|---|---|"]
        for r in ws:
            w = r["webhook_side"]
            lines.append(f"| {r['n_services']} (d{r['density']}/p{r['path_len']}/s{r['sources']})"
                         f" | {w['api_read_ms']['p95_ms']:.2f} | {w['analysis_ms']['p95_ms']:.2f}"
                         f" | {w['total_ms']['p95_ms']:.2f} |")
        lines.append("")
    at100 = [r for r in result["rows"] if r["n_services"] == 100]
    if at100:
        worst = max(at100, key=lambda r: r["added_p95_ms"])
        verdict = "MET" if worst["added_p95_ms"] < 100 else "NOT met"
        lines.append(
            f"Provisional target (< 100 ms added p95 at 100 services): **{verdict}** - worst "
            f"configuration at 100 services adds {worst['added_p95_ms']:.1f} ms."
        )
        lines.append("")
    return "\n".join(lines)


__all__ = ["CONDITIONS", "measure_config", "percentile", "render_markdown", "run_live_bench"]
