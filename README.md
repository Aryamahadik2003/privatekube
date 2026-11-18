# Privacy Policy Firewall for Kubernetes

Purpose-based data-flow enforcement at deployment time (DS 593, Fall 2026 - Laukik Rahul Khade, Arya Mahadik).

A Kubernetes **validating admission webhook** that answers one question before a change is
admitted: *can sensitive data now reach a public Service that was declared for a different
purpose?* It builds a data-flow graph from PVC annotations, label selectors and declared
`depends-on` edges, searches it breadth-first from every sensitive PVC, and rejects the change
with the exact path, endpoint and purpose mismatch.

```
Sensitive PVC -> db Deployment -> db Service -> backend Deployment -> public Service
 (medical)                                                            (advertising)  => DENIED
```

> **Status: foundation, ~50% of the proposal.** Policy engine, webhook, evaluation harness and
> deploy artifacts exist and are tested locally. Nothing has been run against a real cluster yet.
> Read [docs/PROGRESS.md](docs/PROGRESS.md) first for what is done, what worked, what did not.

## Quick start (light - no Docker, no cluster)

```bash
make venv          # one-off: .venv with PyYAML, pytest, ruff (small)
make test          # 205 tests, ~15 s
make demo-offline  # safe manifests pass, the transitive mismatch is rejected with its path
make eval          # RQ1/RQ3 over the 30-scenario corpus -> results/EVAL_REPORT.md
make bench         # light RQ2 micro-benchmark          -> results/BENCH_REPORT.md
```

Everything also works without `make`: `PYTHONPATH=src .venv/bin/python -m privacyfw --help`.

## Annotations

| Annotation | On | Written by | Meaning |
|---|---|---|---|
| `privacy.example.org/sensitive: "true"` | PVC | operator | marks the data sensitive |
| `privacy.example.org/purpose: "medical"` | PVC, public Service | operator | the single purpose (exact, case-sensitive match) |
| `privacy.example.org/depends-on: "demo/db,demo/cache"` | Pod / Deployment **pod template** | developer | Services this workload talks to |

Public = Service of type `LoadBalancer` or `NodePort`. Only the operator group
(`privacy-operators` by default) may add, change or remove `sensitive` / `purpose`.

## CLI

| Command | What it does |
|---|---|
| `pfw check PATH...` | apply manifests one by one through the full admission pipeline, offline |
| `pfw audit PATH...` | audit a whole manifest set for violations and unresolved references |
| `pfw graph PATH...` | print the graph as Mermaid or DOT, violation path highlighted |
| `pfw eval` | run the scenario corpus, compare with the baseline, write `results/` |
| `pfw bench` | light latency micro-benchmark (`--transport http`, `--read-delay-ms`, `--grid full`) |
| `pfw serve` | run the HTTPS webhook (`--state kube` in a cluster, `--state memory` locally) |

## Layout

```
src/privacyfw/   engine + webhook (stdlib-only runtime; PyYAML for CLI/eval)
  annotations.py normalize.py graph.py policy.py explain.py authz.py   <- the policy engine
  admission.py server.py kubeapi.py state.py                          <- the webhook
  scenarios.py evaluation.py effort.py bench.py builders.py viz.py audit.py manifests.py cli.py
scenarios/       30 scenario files (compact YAML -> real manifests) with manual expectations
deploy/          namespace, RBAC, webhook Deployment/Service, ValidatingWebhookConfiguration, demo manifests
scripts/         gen_certs.sh (works), kind_up.sh + demo_cluster.sh (written, NOT yet run)
tests/           205 tests: unit, scenario corpus, HTTP/TLS server, fake API server, CLI, deploy checks
results/         generated evaluation and benchmark reports
docs/            PROGRESS.md (start here), ARCHITECTURE.md, DEMO.md
```

## Docs

- [docs/PROGRESS.md](docs/PROGRESS.md) - what we built, results, what worked / did not, what is left
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) - graph model, decision pipeline, every design decision and deviation
- [docs/DEMO.md](docs/DEMO.md) - the script for showing this
