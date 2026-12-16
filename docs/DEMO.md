# Extended demo (about 8 minutes)

For a six-minute class presentation, rehearse the live demo and use the saved results below.

Part A needs nothing but Python. Part B needs a running Docker or Podman engine, Kind,
and kubectl. With Podman, run `podman machine start`, verify `podman info`, then
`PFW_CONTAINER_RUNTIME=podman make kind-up`. It is the live demonstration the proposal promises:
*Kubernetes accepting matching-purpose exposure and
rejecting a transitive mismatch with an explanation.*

## A. Offline (no container engine, no cluster)

1. **The approach in one picture** - `pfw graph` prints Mermaid with the violating path in red:

   ```bash
   PYTHONPATH=src .venv/bin/python -m privacyfw graph deploy/demo/safe deploy/demo/unsafe
   ```

2. **Safe manifests pass, the transitive mismatch is rejected with its path:** `make demo-offline`

3. **Why a graph and not just mounts + selectors** - the baseline accepts it:

   ```bash
   PYTHONPATH=src .venv/bin/python -m privacyfw check --analyzer baseline deploy/demo/safe deploy/demo/unsafe
   ```

4. **Evaluation** - `make eval`, open [results/EVAL_REPORT.md](../results/EVAL_REPORT.md).

## B. On a real cluster

```bash
make kind-up        # image, Kind cluster, certs, RBAC, webhook, ValidatingWebhookConfiguration
make kind-demo      # the live demo below, as alice (operator) and bob (developer)
```

What to point at in `make kind-demo`:

1. the operator creates the sensitive `patients` PVC and the approved `portal` Service (accepted);
2. `kubectl apply` of `deploy/demo/unsafe/10-ads-lb.yaml` is **rejected by the apiserver** with
   source, endpoint, the four-hop path and `"medical" != "advertising"`;
3. the developer cannot drop the `sensitive` annotation (`UNAUTHORIZED_METADATA_CHANGE`).

Then the three experiments that show what the system does and does not guarantee:

```bash
make live-replay    # replay the current corpus; see results/live for the saved run's size
make live-mock      # five mock variants, including a used public-only database path denied by the graph
make live-race      # concurrent updates: documented limitation (39/40 both admitted) vs --serialize (0/40)
```

Results land in [results/live/](../results/live). `make live-rq2` (about an hour, machine idle) re-runs the
latency campaign. The final report is submitted separately from this code repository.

## C. Talking points

- Approach: PVC annotations + selectors + declared dependencies -> directed graph -> BFS from every sensitive
  PVC -> reject only violations the request *introduces*, with source/path/endpoint/mismatch.
- Honest limits, each demonstrated rather than asserted: undeclared dependencies are invisible
  (`undeclared-real-transfer`), a declared path that carries nothing is still rejected (`unused-path-mismatch`),
  simultaneous requests can both pass (and the audit catches it).
- Engineering lesson: five problems appeared only on a real cluster ([ARCHITECTURE.md](ARCHITECTURE.md) section 6),
  one of them a flat 45 ms Nagle/delayed-ACK stall that no in-process benchmark could show.
