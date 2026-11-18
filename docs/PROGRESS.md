# Progress report: what we did, what worked, what did not

_Written 2026-11-17. Everything below was run on a laptop with no Docker/Kind involved; commands to
reproduce are at the bottom._

## TL;DR

- **Built ~50% of the proposal** (my estimate and the weighting are in section 6): the complete
  policy engine, the admission webhook, the evaluation harness for RQ1/RQ3, a light RQ2 benchmark,
  and the cluster deploy artifacts.
- **205 automated tests pass in ~15 s**, lint clean. 30-scenario corpus: firewall **36/36 correct
  decisions (0 FP, 0 FN), 11/11 expected paths, 11/11 complete explanations**; the proposal's baseline
  gets 28/36 (8 false negatives, all multi-hop / dependency cases).
- **Never run against a real cluster.** No Docker build, no Kind, no `kubectl apply`, no real
  kube-apiserver. Those pieces are written and statically checked only. That is the main risk left.
- One unexpected performance finding, fixed with measurements (section 4).

## 1. What exists

Mapped to the proposal:

| Proposal | Where | State |
|---|---|---|
| Sec 2 annotations (`sensitive`, `purpose`, `depends-on`), strict parsing | [annotations.py](../src/privacyfw/annotations.py), [normalize.py](../src/privacyfw/normalize.py) | done, tested |
| Sec 3 graph construction (PVC, Pod, Deployment, selector Services, bidirectional edges, unresolved refs rejected) | [graph.py](../src/privacyfw/graph.py) | done, tested |
| Sec 3 BFS policy check + cycle handling + multi-source | [policy.py](../src/privacyfw/policy.py) | done, tested |
| Sec 3 rejection naming source, path, endpoint, mismatch | [explain.py](../src/privacyfw/explain.py) | done, 11/11 complete |
| Sec 4 operator-only metadata changes, old-vs-new comparison, removals | [authz.py](../src/privacyfw/authz.py) | done, tested |
| Sec 4 generated Pods must carry template annotations | [admission.py](../src/privacyfw/admission.py), [graph.py](../src/privacyfw/graph.py) | done (name heuristic) |
| Sec 4 validating webhook, AdmissionReview v1, TLS, bounded timeouts, fail closed | [server.py](../src/privacyfw/server.py), [admission.py](../src/privacyfw/admission.py), [kubeapi.py](../src/privacyfw/kubeapi.py) | done locally; **not exercised by a real kube-apiserver** |
| Sec 4 "existing resources will be audited before enforcement" | [audit.py](../src/privacyfw/audit.py), `pfw audit`, `mode=audit` | done, tested |
| Sec 6 20-30 configurations with manual expectations | [scenarios/](../scenarios) (30) | done |
| Sec 6 RQ1 accuracy + baseline | [evaluation.py](../src/privacyfw/evaluation.py) | done |
| Sec 6 RQ2 latency | [bench.py](../src/privacyfw/bench.py) | **partial** (in-process/loopback only) |
| Sec 6 RQ3 effort + explanations | [effort.py](../src/privacyfw/effort.py), message-completeness check | done (no user study, as proposed) |
| Sec 7 safe/unsafe manifests, automated tests, measurement scripts | [deploy/demo](../deploy/demo), [tests/](../tests), `pfw eval`/`pfw bench` | done |
| Sec 7 live demo on Kind | [scripts/kind_up.sh](../scripts/kind_up.sh), [scripts/demo_cluster.sh](../scripts/demo_cluster.sh) | written, **not run** |
| Sec 6 mock services showing real traffic vs unused path | - | **not started** |
| Sec 7 final report with graphs | - | **not started** |

Ownership suggestion following the proposal's split: **webhook** (Laukik) = `admission.py`,
`server.py`, `kubeapi.py`, `deploy/`, `scripts/`; **graph analysis** (Arya) = `graph.py`, `policy.py`,
`explain.py`, `scenarios/`, `evaluation.py`. Tests and the report are shared.

## 2. Results

### RQ1 enforcement accuracy (`make eval` -> [results/EVAL_REPORT.md](../results/EVAL_REPORT.md))

30 scenarios, 36 counted admission decisions (setup resources are not counted). Positive = deny.

| Analyzer | Accuracy | FP | FN | Precision | Recall |
|---|---|---|---|---|---|
| Firewall vs manual expectations | 100.0% (36/36) | 0 | 0 | 100% | 100% |
| Proposal baseline (mounts + selectors only) | 77.8% (28/36) | 0 | **8** | 100% | 65.2% |
| Firewall vs real-world truth | 97.2% | 0 | **1** | 100% | 95.8% |

- The baseline never over-blocks but misses every case that needs a dependency edge or more than 2 hops:
  multi-hop mismatch, late dependency, cycle, multi-source, request-body exposure, unresolved
  dependency, cross-namespace reference, generated-Pod mismatch.
- The one false negative against *truth* is `omitted-dependency-known-miss`: the backend really calls the
  database but never declared it. The graph cannot know. This is the proposal's own stated assumption, and
  we report it instead of hiding it.
- Race: two concurrent updates each pass against the same snapshot; the audit then finds 1 violation
  (`concurrent-updates-race`). The limitation is demonstrated, not fixed.

### RQ3 effort and explanations

- Every violation rejection contains source, endpoint, each hop and both purposes: **11/11**.
- Privacy annotation lines per scenario: mean 2.9, max 6 (mean 5.6% of manifest lines). Operators write 2
  lines per sensitive PVC and 1 per public Service; developers write **one** `depends-on` line per workload.
  (Counted over the scenario corpus, which is small and synthetic; no user study.)

### RQ2 performance (`make bench` -> [results/BENCH_REPORT.md](../results/BENCH_REPORT.md))

Analysis cost only, **excluding** the real API-server round trip, on one laptop (Python 3.12, arm64 macOS).
1 run x 30 measured calls per configuration (5 warm-up), so p95 is noisy; the proposal's protocol is
3 runs x 100 on a real cluster and has **not** been done.

| services | in-process added p95 | loopback HTTP added p95 |
|---|---|---|
| 10 | 0.57 ms | 0.21 ms |
| 50 | 2.26 ms | 2.69 ms |
| 100 | 4.56 ms | 4.47 ms |
| 50 services, 5 sources (worst in-process point) | 6.40 ms | 4.11 ms |
| 100 services + 20 ms simulated API read | 34.7 ms | - |

The provisional target is < 100 ms added p95 at 100 services. The analysis is far below it; what remains
unknown is the real API read time (4 parallel LISTs per request) and the no-webhook baseline.

## 3. Verification log (all run today)

| Check | Result |
|---|---|
| `pytest` | 205 passed, ~15 s |
| `ruff check src tests` | clean |
| 30-scenario corpus through the full pipeline | all expectations met, paths exact |
| TLS: `gen_certs.sh` -> real `ssl` server -> trusted client with SAN `pfw-webhook.privacy-firewall.svc`; untrusted + plaintext clients refused; server survives failed handshakes | passes |
| Real `pfw serve` process (HTTP and TLS), POST allow + deny, `SIGTERM` -> exit 0 | passes (subprocess test) |
| Kubernetes API reader against a fake API server: pagination, token rotation, timeouts, errors, namespace validation | passes |
| API outage -> deny, uid echoed (fail closed) | passes |
| Deploy artifacts: YAML parses; webhook is `failurePolicy: Fail`, `timeoutSeconds <= 10`, no subresources/wildcards/DELETE, opt-in namespace selector; rules cover exactly the kinds the code enforces; RBAC is get/list only; Deployment runs non-root with flags that `pfw serve` really accepts; scripts pass `bash -n` | passes (static) |
| `pip install -e .` and the `pfw` entry point | works |

## 4. What worked

- **Stdlib-only runtime.** Webhook server, TLS, REST reader and graph engine need nothing but the standard
  library; PyYAML is only for the CLI/eval. The image is small, tests start instantly, nothing heavy ran today.
- **Scenario shorthand -> real manifests.** One compact YAML corpus drives the tests, the RQ1 harness, the
  effort metrics and can be exported as real YAML (`pfw eval --dump-manifests DIR`).
- **"Block only newly introduced violations."** Keeps the webhook usable on a cluster that already has
  violations; they surface as warnings and in `pfw audit`.
- **Measure before optimizing - and the guess was wrong.** I assumed per-request cost was dominated by
  re-normalizing the namespace. Profiling at 100 services said otherwise:

  | stage | before | after |
  |---|---|---|
  | normalize ~200 objects | 1.9 ms | 1.9 ms |
  | `build_graph` | **11.3 ms** (naive service x workload selector scan, O(S x W)) | **1.9 ms** (label index) |
  | BFS | 1.1 ms | 1.1 ms |

  End-to-end added p95 at 100 services fell from 12.9 ms to 4.6 ms. A randomized test checks the indexed
  matcher against the naive semantics.
- **Baseline comparison.** Having the proposal's baseline implemented as a switch (`--analyzer baseline`)
  makes the value of graph search measurable instead of asserted.

## 5. What did not work / surprises / caveats

- **First full test run: 7 failures. None were in the engine.** One broken line in my fake API server (a
  variable used before assignment) caused 5; one test assumed the in-cluster CA file exists; one asserted a
  Mermaid class that the violation highlight (correctly) overrides. All fixed in the tests.
- **My perf hypothesis was wrong** (above). Worth remembering when we optimize anything else.
- **Small benchmark sample.** 30 samples per point means p95 is effectively "second slowest" and varies run to
  run (e.g. 50 services / 5 sources: 6.4 ms vs 4.1 ms between the two transports). Do not quote single
  numbers from this run in the report; redo with the proposal's 3 x 100 protocol on Kind.
- **No web research was used.** AdmissionReview v1 shapes, the `status`/`warnings` fields and webhook config
  semantics come from existing knowledge, not looked up today. They are the first things to confirm against a
  live API server (warnings are truncated to 250 chars as a precaution).
- **Cert script tested with the macOS `openssl` (LibreSSL 3.3.6) only.** It uses config files rather than
  `-addext`, so it should also work with OpenSSL 1.1/3.x, but that is untested.
- **Pods LIST per request** can be large on a busy namespace; there is no cache. Fine for the demo, a risk
  for the RQ2 numbers at scale.
- **Generated-Pod ownership is a naming heuristic.** Resolving ReplicaSet ownerReferences through the API is
  the exact (slower) alternative.

## 6. Coverage estimate (~50%)

Weights are my estimate of effort, not a measurement; change them if you disagree.

| Work package | Weight | Credit | Why |
|---|---|---|---|
| Annotations + validation | 5 | 5 | done |
| Graph + BFS + explanations | 15 | 15 | done, tested |
| Webhook server (AdmissionReview, TLS, fail-closed, operator guard, audit mode) | 12 | 10 | works locally; not yet hit by a real apiserver |
| Cluster integration (image, Kind, RBAC, `ValidatingWebhookConfiguration`) | 12 | 3 | written + statically checked, never applied |
| Scenario corpus + RQ1 harness + baseline | 12 | 11 | mock-service traffic demo missing |
| RQ2 measurement | 12 | 3 | harness + in-process numbers only |
| RQ3 | 4 | 4 | done |
| Mock services + live demo | 10 | 1 | offline demo only |
| Concurrency test in a live cluster | 3 | 1 | simulated only |
| Final report + graphs | 15 | 0 | not started (these docs are the raw material) |
| **Total** | **100** | **53** | |

## 7. Next steps, in order

1. **Cluster bring-up** (`make kind-up`, then `make kind-demo`): fix whatever the real apiserver disagrees
   with. Highest risk, highest value. Watch: cert SANs, `Service` -> Pod networking, response `status`.
2. **Real RQ2**: no-webhook vs allow-only vs full on Kind, 20 warm-up + 100 measured x 3 runs, 10/50/100
   services, density/path/source sweeps (`pfw bench --grid full` is the in-process analogue); record API read
   time from the `api_read_ms` field in the webhook log.
3. **Mock services** showing a real multi-hop transfer vs an unused path (possible vs actual exposure).
4. **Live concurrency test**: fire simultaneous applies and confirm the documented race, then confirm
   `pfw audit` catches the result.
5. Optional hardening if time: namespace-state TTL cache, exact ReplicaSet ownership, cert rotation.
6. **Final report**: reuse `results/` tables and `pfw graph` output for figures.

## 8. Reproduce

```bash
make venv && make test           # 205 passed
make eval                        # results/EVAL_REPORT.md (+ eval_summary.json, eval_records.json)
make bench                       # results/BENCH_REPORT.md
PYTHONPATH=src .venv/bin/python -m privacyfw bench --transport http --out results/http
PYTHONPATH=src .venv/bin/python -m privacyfw bench --grid single --sizes 100 --read-delay-ms 20 --out results/read_delay_20ms
make demo-offline                # the last manifest is rejected on purpose (make shows the error as ignored)
```
