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

> **Status: complete against the proposal.** Policy engine, webhook, deployment on a real Kind cluster,
> live evaluation (RQ1/RQ2/RQ3), mock-service demo, concurrency and fail-closed experiments, and the final
> report are all built and run. Start with [docs/PROGRESS.md](docs/PROGRESS.md) (what was done, results,
> what went wrong) and `report/report.pdf` (`make report`).

## Quick start

Offline (no container engine, no cluster):

```bash
make venv          # one-off: .venv with PyYAML, pytest, ruff (Python 3.10+; set PYTHON=... if needed)
make test          # unit, scenario, TLS server, fake-apiserver, CLI and deploy checks
make demo-offline  # safe manifests pass, the transitive mismatch is rejected with its path
make eval          # RQ1/RQ3 over the 31-scenario corpus -> results/EVAL_REPORT.md
```

On a real cluster (Kind + kubectl + a running Docker or Podman engine):

```bash
make kind-up           # image, Kind cluster, certs, RBAC, webhook, ValidatingWebhookConfiguration (~40 s)
make kind-demo         # live demo: operator/developer personas, allow + transitive deny with path
make live-replay       # replay the scenario corpus against the real apiserver (+ live baseline)
make live-mock         # mock services: possible vs actual exposure
make live-race         # concurrent updates: documented limitation vs --serialize
make live-failclosed   # webhook down / cannot read the API
make live-rq2          # latency campaign, about an hour, leave the machine idle
make report            # figures + tables + report/report.pdf from results/
```

On macOS with Podman, start the VM first (`podman machine start`), verify `podman info`,
then run `PFW_CONTAINER_RUNTIME=podman make kind-up`. The scripts set Kind's Podman
provider automatically. They use Docker if it is the available running engine, or
you can select it with `PFW_CONTAINER_RUNTIME=docker`. Use the same runtime selection
for `make image`, `make redeploy`, and `make kind-down`. A successful `podman machine
start` message alone does not establish that the VM is still available; check
`podman info` before creating the cluster.

Everything also works without `make`: `PYTHONPATH=src .venv/bin/python -m privacyfw --help`.

## Annotations

| Annotation | On | Written by | Meaning |
|---|---|---|---|
| `privacy.example.org/sensitive: "true"` | PVC | operator | marks the data sensitive |
| `privacy.example.org/purpose: "medical"` | PVC, public Service | operator | the single purpose (exact, case-sensitive match) |
| `privacy.example.org/depends-on: "demo/db,demo/cache"` | Pod / Deployment **pod template** | developer | Services this workload talks to |

Public = Service of type `LoadBalancer` or `NodePort`. Only the operator group
(`privacy-operators` by default) may add, change or remove `sensitive` / `purpose`.

The graph checks possible reachability, not database fields or HTTP payloads. If a backend reads a
sensitive database but sends only public aggregates to ads, the firewall still denies a mismatched
public Service. Scenario `public-only-database-flow-known-overblock` records this conservative
false positive against its stipulated payload truth. To admit such a design with the current system,
separate the public data into a non-sensitive store and exporter so the sensitive PVC has no path to ads.

Deployment-generated Pods are checked against their template's dependencies, PVC mounts and routing
labels. A Pod that differs stays visible to the graph audit and is denied on admission. Services that
select the ReplicaSet-added `pod-template-hash` are analyzed against the actual Pods.

## CLI

| Command | What it does |
|---|---|
| `pfw check PATH...` | apply manifests one by one through the full admission pipeline, offline |
| `pfw audit PATH...` / `--cluster` | audit manifests, or every non-system namespace of the live cluster, for violations and unresolved references (run before enabling enforcement) |
| `pfw graph PATH...` | print the graph as Mermaid or DOT, violation path highlighted |
| `pfw eval` | run the scenario corpus, compare with the baseline, write `results/` |
| `pfw bench` | light latency micro-benchmark (`--transport http`, `--read-delay-ms`, `--grid full`) |
| `pfw serve` | run the HTTPS webhook (`--state kube` in a cluster, `--state memory` locally); opt-in `--serialize` closes the concurrency window |
| `pfw live replay\|race\|mock\|failclosed\|bench` | experiments against a real Kind cluster, results in `results/live/` |

## Layout

```
src/privacyfw/   engine + webhook (stdlib-only runtime; PyYAML for CLI/eval)
  annotations.py normalize.py graph.py policy.py explain.py authz.py   <- the policy engine
  admission.py server.py kubeapi.py state.py                          <- the webhook
  scenarios.py evaluation.py effort.py bench.py builders.py viz.py audit.py manifests.py cli.py
  livekube.py livetests.py livebench.py livereport.py mockservice.py                  <- live (real cluster) tooling
scenarios/       31 scenario files (compact YAML -> real manifests) with manual expectations
deploy/          namespace, RBAC, webhook Deployment/Service, ValidatingWebhookConfiguration, demo manifests
scripts/         container_runtime.sh, build_image.sh, kind_up.sh, kind_down.sh, redeploy.sh,
                 gen_certs.sh, demo_cluster.sh, live_rq2.sh, make_report.py
tests/           unit, scenario corpus, HTTP/TLS server, keep-alive, serialize, fake API server, CLI, deploy checks
results/         offline reports; results/live/ = real-cluster data and reports
report/          final report (LaTeX, built from results/ by `make report`)
docs/            PROGRESS.md (start here), ARCHITECTURE.md, DEMO.md
```

## Docs

- [docs/PROGRESS.md](docs/PROGRESS.md) - what we built, results, what worked / did not, what is left
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) - graph model, decision pipeline, every design decision and deviation
- [docs/DEMO.md](docs/DEMO.md) - the script for showing this
- [docs/PRESENTATION.md](docs/PRESENTATION.md) - six-minute class presentation and live demo
