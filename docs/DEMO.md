# Showing this (about 5 minutes)

Everything in part A runs on the laptop with no Docker and no cluster.

## A. Works today

1. **The approach in one picture** - `pfw graph` prints Mermaid with the violating path in red:

   ```bash
   PYTHONPATH=src .venv/bin/python -m privacyfw graph deploy/demo/safe deploy/demo/unsafe
   ```

   Paste the output into any Mermaid viewer (e.g. mermaid.live).

2. **Safe manifests pass, the transitive mismatch is rejected with its path:**

   ```bash
   make demo-offline
   ```

   Point at: five `[ALLOW]`, then `[DENY ] Service demo/ads` with the 4-hop path
   `patients -> db -> Service db -> backend -> Service ads` and `"medical" != "advertising"`.
   No single hop looks wrong; only the graph shows it.

3. **Why a graph and not just mounts + selectors** - the baseline accepts it:

   ```bash
   PYTHONPATH=src .venv/bin/python -m privacyfw check --analyzer baseline deploy/demo/safe deploy/demo/unsafe
   ```

4. **Evaluation** - `make eval`, open [results/EVAL_REPORT.md](../results/EVAL_REPORT.md): firewall 36/36
   vs baseline 28/36, the 8 baseline misses, the one honest miss against ground truth.

5. **Operator guard** - a developer cannot create the annotated PVC:

   ```bash
   PYTHONPATH=src .venv/bin/python -m privacyfw check --as developer deploy/demo/safe
   ```

6. **Cheap performance** - `make bench` (about 2 s): analysis adds about 4.6 ms p95 at 100 services.

## B. Talking points (see [PROGRESS.md](PROGRESS.md) for detail)

- Approach: PVC annotations + selectors + declared dependencies -> directed graph -> BFS from every sensitive
  PVC -> reject only violations the request *introduces*, with source/path/endpoint/mismatch.
- Worked: 100% on the 30-scenario corpus, baseline misses 8; explanations 11/11 complete; stdlib-only runtime;
  profiling found and fixed a 6x slowdown in graph construction.
- Did not / not yet: never run on a real cluster; latency is analysis-only; no mock-service traffic demo;
  concurrency race is demonstrated but not solved; undeclared dependencies are invisible by design.

## C. Cluster demo (written, NOT yet run - expect to debug)

Needs Docker and Kind; this is the heavy part and was intentionally skipped.

```bash
make kind-up      # docker build, kind create, load image, certs, RBAC, webhook, ValidatingWebhookConfiguration
make kind-demo    # operators/developers simulated with kubectl --as / --as-group
```
