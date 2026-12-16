"""``pfw`` command line.

  pfw check  PATH...   apply manifests one by one through the admission pipeline (offline)
  pfw audit  PATH...   audit a whole manifest set (all violations, all issues)
  pfw graph  PATH...   print the data-flow graph (mermaid | dot)
  pfw eval             run the scenario corpus: RQ1 accuracy + baseline + RQ3 (writes results/)
  pfw bench            light RQ2 micro-benchmark (writes results/)
  pfw serve            run the HTTPS admission webhook
  pfw live ...         experiments on a real (Kind) cluster: replay | race | mock | bench
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Optional

from . import __version__
from .admission import DEFAULT_EXEMPT_NAMESPACES, AdmissionController, Config
from .audit import audit_objects
from .builders import ACTORS, admission_review
from .explain import format_issue, format_violation
from .manifests import load_documents
from .models import SUPPORTED_KINDS
from .state import InMemoryClusterState, object_key
from .viz import to_dot, to_mermaid

DEFAULT_SCENARIOS = "scenarios"
DEFAULT_RESULTS = "results"


def _csv(value: str) -> tuple[str, ...]:
    return tuple(v.strip() for v in value.split(",") if v.strip())


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


# ------------------------------------------------------------------------------ check


def cmd_check(args: argparse.Namespace) -> int:
    docs = load_documents(args.paths)
    state = InMemoryClusterState()
    controller = AdmissionController(
        state, Config(operator_groups=_csv(args.operator_groups), analyzer=args.analyzer)
    )
    denied = 0
    for doc in docs:
        kind, ns, name = object_key(doc)
        label = f"{kind} {ns}/{name}"
        if kind not in SUPPORTED_KINDS:
            print(f"[SKIP ] {label} (kind not modelled)")
            continue
        old = state.get(kind, ns, name)
        review = admission_review("UPDATE" if old else "CREATE", doc, old=old, actor=args.actor)
        review["request"]["userInfo"]["groups"] = list(
            _csv(args.operator_groups) if args.actor == "operator" else ("developers",)
        )
        decision = controller.decide(review["request"])
        if decision.blocking:
            denied += 1
            print(f"[DENY ] {label}")
            print("        " + decision.message.replace("\n", "\n        "))
        else:
            state.apply(doc)
            print(f"[ALLOW] {label}")
            for w in decision.warnings:
                print(f"        warning: {w}")
    print(f"\n{len(docs)} manifest(s): {denied} denied.")
    return 1 if denied else 0


# ------------------------------------------------------------------------------ audit


def cmd_audit(args: argparse.Namespace) -> int:
    if args.cluster:
        # "Existing resources will be audited before enforcement" (proposal section 4), live.
        from .livekube import KubeClient, kubectl

        kc = KubeClient(args.context)
        namespaces = args.namespace or [
            line for line in kubectl(
                "get", "ns", "-o", "jsonpath={range .items[*]}{.metadata.name}{'\\n'}{end}",
                context=args.context).splitlines()
            if line and line not in DEFAULT_EXEMPT_NAMESPACES and line != "local-path-storage"
        ]
        objects = [o for ns in namespaces for o in kc.list_objects(ns)]
    else:
        if not args.paths:
            print("error: give manifest paths or --cluster", file=sys.stderr)
            return 2
        objects = load_documents(args.paths)
    report = audit_objects(objects)
    for issue in report.issues:
        print(format_issue(issue) + "\n")
    for violation in report.violations:
        print(format_violation(violation) + "\n")
    namespaces = ", ".join(report.graphs) or "(none)"
    print(
        f"audited namespaces: {namespaces}; {len(report.violations)} violation(s), "
        f"{len(report.issues)} issue(s)."
    )
    return 0 if report.clean else 1


# ------------------------------------------------------------------------------ graph


def cmd_graph(args: argparse.Namespace) -> int:
    report = audit_objects(load_documents(args.paths))
    render = to_dot if args.format == "dot" else to_mermaid
    for ns, graph in report.graphs.items():
        violations = [v for v in report.violations if v.source.namespace == ns]
        print(f"%% namespace {ns}" if args.format == "mermaid" else f"// namespace {ns}")
        print(render(graph, violations))
    return 0


# ------------------------------------------------------------------------------ eval


def cmd_eval(args: argparse.Namespace) -> int:
    from .evaluation import run_corpus, summarize, write_reports

    result = run_corpus(args.scenarios)
    if args.dump_manifests:
        import yaml

        from .scenarios import load_scenarios, scenario_manifests

        out = Path(args.dump_manifests)
        out.mkdir(parents=True, exist_ok=True)
        for scn in load_scenarios(args.scenarios):
            text = yaml.safe_dump_all(scenario_manifests(scn), sort_keys=False)
            (out / f"{scn['name']}.yaml").write_text(text, encoding="utf-8")
    paths = write_reports(result, args.out)
    s = summarize(result)
    f, b = s["full_vs_expected"], s["baseline_vs_expected"]
    print(f"scenarios: {s['scenario_count']}  counted decisions: {f['decisions']}")
    print(
        f"firewall : accuracy {f['accuracy']:.3f}  FP {f['fp']}  FN {f['fn']}  "
        f"paths {f['path_correct']}/{f['path_checked']}  "
        f"messages {f['messages_complete']}/{f['messages_checked']}"
    )
    print(f"baseline : accuracy {b['accuracy']:.3f}  FP {b['fp']}  FN {b['fn']}")
    print("wrote: " + ", ".join(str(p) for p in paths))
    return 0 if s["full_all_checks_ok"] else 1


# ------------------------------------------------------------------------------ bench


def cmd_bench(args: argparse.Namespace) -> int:
    from .bench import render_markdown, run_benchmark

    result = run_benchmark(
        sizes=args.sizes,
        grid_kind=args.grid,
        warmup=args.warmup,
        measured=args.measured,
        runs=args.runs,
        transport=args.transport,
        read_delay_ms=args.read_delay_ms,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "bench.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (out / "BENCH_REPORT.md").write_text(render_markdown(result), encoding="utf-8")
    print(render_markdown(result))
    return 0


# ------------------------------------------------------------------------------ serve


def cmd_serve(args: argparse.Namespace) -> int:
    from .kubeapi import KubeApi, KubeClusterState
    from .server import make_server

    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    config = Config(
        operator_groups=_csv(args.operator_groups),
        operator_users=_csv(args.operator_users),
        exempt_namespaces=_csv(args.exempt_namespaces),
        mode=args.mode,
        analyzer=args.analyzer,
        serialize=args.serialize,
        pending_ttl_s=args.pending_ttl,
    )
    if args.state == "memory":
        docs = load_documents(args.seed) if args.seed else []
        state: object = InMemoryClusterState(docs)
    elif args.api_server:
        api = KubeApi(
            args.api_server,
            token_file=args.token_file or None,
            ca_file=args.ca_file or None,
            timeout=args.api_timeout,
            keepalive=args.api_keepalive,
        )
        state = KubeClusterState(api)
    else:
        state = KubeClusterState(
            KubeApi.in_cluster(timeout=args.api_timeout, keepalive=args.api_keepalive)
        )
    controller = AdmissionController(state, config, log_decisions=True)  # type: ignore[arg-type]
    server = make_server(
        controller, args.host, args.port, args.tls_cert or None, args.tls_key or None,
        bench_endpoints=args.bench_endpoints, legacy_wire=args.legacy_wire,
    )
    scheme = "https" if args.tls_cert else "http"
    logging.info(
        json.dumps(
            {"event": "listening", "url": f"{scheme}://{args.host}:{server.server_port}/validate",
             "mode": config.mode, "operator_groups": config.operator_groups}
        )
    )
    def drain_then_stop() -> None:
        # Fail readiness and answer `Connection: close` for a few seconds so the API server stops
        # reusing connections to this pod before it disappears (no resets during rollouts).
        server.draining.set()  # type: ignore[attr-defined]
        time.sleep(max(0.0, args.drain_seconds))
        server.shutdown()

    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=drain_then_stop).start())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


# ------------------------------------------------------------------------------ live


def _live_client(args: argparse.Namespace):
    from .livekube import KubeClient

    return KubeClient(args.context)


def _env_pairs(items: Optional[Sequence[str]]) -> dict[str, Optional[str]]:
    out: dict[str, Optional[str]] = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        out[key] = value if sep else None
    return out


def cmd_live_replay(args: argparse.Namespace) -> int:
    from . import livekube as lk
    from .livereport import render_replay
    from .livetests import run_replay, write_json

    kc = _live_client(args)
    out = Path(args.out)
    runs = {}
    analyzers = ["full", "baseline"] if args.with_baseline else ["full"]
    try:
        for analyzer in analyzers:
            lk.set_webhook_env({"PFW_ANALYZER": analyzer}, args.context)
            print(f"== live replay, analyzer={analyzer}")
            runs[analyzer] = run_replay(kc, args.scenarios, analyzer, only=args.only)
            write_json(out / f"replay_{analyzer}.json", runs[analyzer])
    finally:
        lk.set_webhook_env({"PFW_ANALYZER": "full"}, args.context)
        if not args.keep:
            for r in runs.values():
                for ns in r["summary"]["namespaces"]:
                    kc.delete_namespace(ns)
    text = render_replay(runs["full"], runs.get("baseline"))
    (out / "LIVE_REPLAY_REPORT.md").write_text(text, encoding="utf-8")
    f = runs["full"]["summary"]
    print(text.split("### Per-step")[0])
    return 0 if f["all_checks_ok"] and not f["infrastructure_errors"] else 1


def cmd_live_race(args: argparse.Namespace) -> int:
    from . import livekube as lk
    from .livereport import render_race
    from .livetests import run_race, write_json

    kc = _live_client(args)
    if args.env:
        lk.set_webhook_env(_env_pairs(args.env), args.context)
    result = run_race(kc, args.scenarios, trials=args.trials,
                      sequential_trials=args.sequential_trials)
    result["variant"] = args.variant
    result["webhook_env"] = lk.webhook_env(args.context)
    out = Path(args.out)
    write_json(out / f"race_{args.variant}.json", result)
    text = render_race(result)
    (out / f"LIVE_RACE_{args.variant}.md").write_text(text, encoding="utf-8")
    print(text)
    if not args.keep:
        for ns in result["namespaces"]:
            kc.delete_namespace(ns)
    return 0 if result["summary"]["sequential_both_admitted"] == 0 else 1


def cmd_live_failclosed(args: argparse.Namespace) -> int:
    from .livereport import render_failclosed
    from .livetests import run_failclosed, write_json

    kc = _live_client(args)
    result = run_failclosed(kc, args.context)
    out = Path(args.out)
    write_json(out / "failclosed.json", result)
    text = render_failclosed(result)
    (out / "LIVE_FAILCLOSED_REPORT.md").write_text(text, encoding="utf-8")
    print(text)
    return 0 if result["all_ok"] else 1


def cmd_live_mock(args: argparse.Namespace) -> int:
    from .livereport import render_mock
    from .livetests import run_mock_demo, write_json

    kc = _live_client(args)
    result = run_mock_demo(kc)
    out = Path(args.out)
    write_json(out / "mock.json", result)
    text = render_mock(result)
    (out / "LIVE_MOCK_REPORT.md").write_text(text, encoding="utf-8")
    print(text)
    if not args.keep:
        for ns in result["namespaces"]:
            kc.delete_namespace(ns)
    return 0 if all(v["validated"] for v in result["variants"]) else 1


def cmd_live_bench(args: argparse.Namespace) -> int:
    from .livebench import render_markdown, run_live_bench
    from .livetests import write_json

    kc = _live_client(args)
    result = run_live_bench(
        kc, sizes=args.sizes, grid_kind=args.grid, warmup=args.warmup, measured=args.measured,
        runs=args.runs, variant=args.variant, env=_env_pairs(args.env), certs_dir=args.certs,
        context=args.context,
    )
    out = Path(args.out)
    write_json(out / f"bench_{args.variant}.json", result)
    text = render_markdown(result)
    (out / f"LIVE_BENCH_{args.variant}.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


# ------------------------------------------------------------------------------ parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pfw", description=__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=f"pfw {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="apply manifests sequentially through admission (offline)")
    c.add_argument("paths", nargs="+")
    c.add_argument("--as", dest="actor", choices=sorted(ACTORS), default="operator")
    c.add_argument("--operator-groups", default=_env("PFW_OPERATOR_GROUPS", "privacy-operators"))
    c.add_argument("--analyzer", choices=["full", "baseline"], default="full")
    c.set_defaults(func=cmd_check)

    a = sub.add_parser("audit", help="audit manifests or a live cluster for violations")
    a.add_argument("paths", nargs="*")
    a.add_argument("--cluster", action="store_true", help="audit the live cluster instead of files")
    a.add_argument("--context", default="kind-pfw", help="kubectl context for --cluster")
    a.add_argument("--namespace", "-n", action="append",
                   help="namespace to audit with --cluster (repeatable; default: all non-system)")
    a.set_defaults(func=cmd_audit)

    g = sub.add_parser("graph", help="print the data-flow graph")
    g.add_argument("paths", nargs="+")
    g.add_argument("--format", choices=["mermaid", "dot"], default="mermaid")
    g.set_defaults(func=cmd_graph)

    e = sub.add_parser("eval", help="run the scenario corpus (RQ1/RQ3) and write reports")
    e.add_argument("--scenarios", default=DEFAULT_SCENARIOS)
    e.add_argument("--out", default=DEFAULT_RESULTS)
    e.add_argument("--dump-manifests", help="also write each scenario as real YAML manifests")
    e.set_defaults(func=cmd_eval)

    b = sub.add_parser("bench", help="light RQ2 micro-benchmark")
    b.add_argument("--sizes", type=int, nargs="+", default=[10, 50, 100])
    b.add_argument("--grid", choices=["single", "sizes", "ofat", "full"], default="ofat")
    b.add_argument("--warmup", type=int, default=5)
    b.add_argument("--measured", type=int, default=30)
    b.add_argument("--runs", type=int, default=1)
    b.add_argument("--transport", choices=["inproc", "http"], default="inproc")
    b.add_argument("--read-delay-ms", type=float, default=0.0)
    b.add_argument("--out", default=DEFAULT_RESULTS)
    b.set_defaults(func=cmd_bench)

    s = sub.add_parser("serve", help="run the HTTPS admission webhook")
    s.add_argument("--host", default=_env("PFW_HOST", "0.0.0.0"))  # noqa: S104 - container bind
    s.add_argument("--port", type=int, default=int(_env("PFW_PORT", "8443")))
    s.add_argument("--tls-cert", default=_env("PFW_TLS_CERT", ""))
    s.add_argument("--tls-key", default=_env("PFW_TLS_KEY", ""))
    s.add_argument("--mode", choices=["enforce", "audit"], default=_env("PFW_MODE", "enforce"))
    s.add_argument("--operator-groups", default=_env("PFW_OPERATOR_GROUPS", "privacy-operators"))
    s.add_argument("--operator-users", default=_env("PFW_OPERATOR_USERS", ""))
    s.add_argument(
        "--exempt-namespaces",
        default=_env("PFW_EXEMPT_NAMESPACES", ",".join(DEFAULT_EXEMPT_NAMESPACES)),
    )
    s.add_argument("--analyzer", choices=["full", "baseline"],
                   default=_env("PFW_ANALYZER", "full"),
                   help="'baseline' = the proposal's mounts+selectors-only comparison analyzer")
    s.add_argument("--serialize", action="store_true",
                   default=_env("PFW_SERIALIZE", "0") in ("1", "true", "yes"),
                   help="mitigate the concurrency limitation: per-namespace lock + overlay of "
                        "just-admitted objects (single replica)")
    s.add_argument("--pending-ttl", type=float, default=float(_env("PFW_PENDING_TTL", "10")),
                   help="seconds an admitted-but-maybe-not-yet-persisted object is remembered")
    s.add_argument("--api-keepalive", action=argparse.BooleanOptionalAction,
                   default=_env("PFW_API_KEEPALIVE", "1") not in ("0", "false", "no"),
                   help="reuse connections to the API server (default on)")
    s.add_argument("--bench-endpoints", action="store_true",
                   default=_env("PFW_BENCH_ENDPOINTS", "0") in ("1", "true", "yes"),
                   help="also serve POST /allow (always allows) for the RQ2 allow-only condition")
    s.add_argument("--legacy-wire", action="store_true",
                   default=_env("PFW_LEGACY_WIRE", "0") in ("1", "true", "yes"),
                   help="benchmark ablation only: unbuffered writes, no TCP_NODELAY (the bug)")
    s.add_argument("--drain-seconds", type=float, default=float(_env("PFW_DRAIN_SECONDS", "0")),
                   help="after SIGTERM keep serving this long while failing readiness")
    s.add_argument("--state", choices=["kube", "memory"], default=_env("PFW_STATE", "kube"))
    s.add_argument("--seed", nargs="*", help="manifests preloaded into --state memory")
    s.add_argument("--api-server", default=_env("PFW_API_SERVER", ""))
    s.add_argument("--token-file", default=_env("PFW_TOKEN_FILE", ""))
    s.add_argument("--ca-file", default=_env("PFW_CA_FILE", ""))
    s.add_argument("--api-timeout", type=float, default=float(_env("PFW_API_TIMEOUT", "2.0")))
    s.set_defaults(func=cmd_serve)

    live = sub.add_parser("live", help="experiments on a real Kind cluster (needs `make kind-up`)")
    live.add_argument("--context", default="kind-pfw", help="kubectl context (default kind-pfw)")
    live.add_argument("--out", default="results/live")
    lsub = live.add_subparsers(dest="live_command", required=True)

    lr = lsub.add_parser("replay", help="replay the scenario corpus on the cluster (live RQ1)")
    lr.add_argument("--scenarios", default=DEFAULT_SCENARIOS)
    lr.add_argument("--only", nargs="*", help="scenario names to replay (default: all)")
    lr.add_argument("--with-baseline", action="store_true",
                    help="also redeploy the webhook with the baseline analyzer and replay again")
    lr.add_argument("--keep", action="store_true", help="keep the scenario namespaces")
    lr.set_defaults(func=cmd_live_replay)

    lc = lsub.add_parser("race", help="concurrent updates against the live webhook")
    lc.add_argument("--scenarios", default=DEFAULT_SCENARIOS)
    lc.add_argument("--trials", type=int, default=40)
    lc.add_argument("--sequential-trials", type=int, default=10)
    lc.add_argument("--keep", action="store_true")
    lc.add_argument("--variant", default="default", help="label for the output files")
    lc.add_argument("--env", nargs="*", metavar="KEY=VALUE",
                    help="set webhook env first (e.g. PFW_SERIALIZE=1)")
    lc.set_defaults(func=cmd_live_race)

    lf = lsub.add_parser("failclosed", help="webhook down / unable to read the API: fail closed")
    lf.set_defaults(func=cmd_live_failclosed)

    lm = lsub.add_parser("mock", help="mock services: possible vs actual exposure")
    lm.add_argument("--keep", action="store_true")
    lm.set_defaults(func=cmd_live_mock)

    lb = lsub.add_parser("bench", help="live RQ2: none vs allow-only vs full webhook latency")
    lb.add_argument("--sizes", type=int, nargs="+", default=[10, 50, 100])
    lb.add_argument("--grid", choices=["single", "sizes", "ofat", "full"], default="ofat")
    lb.add_argument("--warmup", type=int, default=20)
    lb.add_argument("--measured", type=int, default=100)
    lb.add_argument("--runs", type=int, default=3)
    lb.add_argument("--variant", default="keepalive", help="label for the output files")
    lb.add_argument("--env", nargs="*", metavar="KEY=VALUE",
                    help="set webhook env first (e.g. PFW_API_KEEPALIVE=0)")
    lb.add_argument("--certs", default="deploy/certs")
    lb.set_defaults(func=cmd_live_bench)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
