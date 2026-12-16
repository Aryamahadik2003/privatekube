# Six-minute presentation and demo

Presenters: Laukik Rahul Khade and Arya Mahadik. **Stop at 6:00.** The following two minutes are for questions while the next group sets up.

## Before the timer starts

From the repository root, run `make kind-up` and verify `kubectl get pods -n privacy-firewall`. Keep one terminal at the repository root with a large font. Have `results/live/LIVE_REPLAY_REPORT.md` and `results/live/LIVE_BENCH_final.md` open for the results. Run `make kind-demo` once during rehearsal and verify that the unsafe Service is denied. The command is safe to repeat because it uses `kubectl apply`; the expected denials are handled by the script.

If the cluster is unavailable, use `make demo-offline`. This runs the same safe and unsafe manifests through the admission pipeline locally, but do not describe it as a live Kubernetes rejection.

## Run of show

| Time | On screen | Say / do |
|---|---|---|
| 0:00–0:45 | One path diagram below | State the problem and the policy. |
| 0:45–1:40 | Diagram and three annotations | Explain the graph and the admission decision. |
| 1:40–3:40 | Terminal | Run `make kind-demo`; point to an accepted matching-purpose Service, the rejected advertising Service, and the developer metadata guard. |
| 3:40–4:55 | Results: 34/34, 76.5%, 13.4 ms | Explain accuracy, baseline, and latency with their measurement scope. |
| 4:55–5:40 | Limitations | Explain declared versus actual flow and concurrency. |
| 5:40–6:00 | Closing line | Restate the contribution and stop. |

```text
patients PVC (medical) → db Deployment → db Service
                                   → backend Deployment → ads public Service (advertising)
                                                          ✗ purpose mismatch
```

## Speaker notes

**0:00–0:45 — Problem.** “A Kubernetes deployment can expose sensitive data indirectly. A database may mount a patient record volume, a backend may call that database, and a public Service may route to the backend. Looking only at the public Service or the volume mount misses that chain. We built Privacy Policy Firewall to reject a newly introduced path when the source and public endpoint have different declared purposes.”

**0:45–1:40 — Approach.** “An operator labels a sensitive PVC with its purpose and approves the purpose of a public Service. A developer declares which Services each workload depends on. Our validating admission webhook combines those declarations with mounts and Service selectors into a directed graph. For every sensitive PVC, a breadth-first search finds reachable public Services. If a proposed change introduces a purpose mismatch, Kubernetes rejects it and shows the shortest path and a possible fix. Developers cannot remove or forge the operator's privacy metadata.”

**1:40–3:40 — Live demo.** Run `make kind-demo`. “Here the operator creates a medical PVC and an approved public portal; Kubernetes accepts them. Now we add a public advertising Service. The API server rejects it because it can reach the medical PVC through the database and backend. The rejection names the source, endpoint, every hop, and `medical != advertising`. Finally, Bob, acting as a developer, tries to remove the sensitive annotation. That is rejected too.” Pause after each of the three printed sections so the class can see the result. If output scrolls, scroll back to `PURPOSE_MISMATCH` and the `path:` block. Avoid explaining every resource creation line.

**3:40–4:55 — Results.** “On a real Kind cluster, the webhook got all 34 counted admission decisions right in our 30-scenario corpus. A baseline that checks only mounts and Service selectors got 76.5% and missed eight transitive cases. All 11 expected path explanations appeared in the live rejection text. In a separate dry-run latency campaign, the added p95 admission time was 13.4 milliseconds at 100 Services, below our 100-millisecond target. That is a single-node laptop result, not a production latency guarantee.”

**4:55–5:40 — Limits.** “This is a check of possible paths, not proof of actual data movement. An undeclared dependency let three mock records through. If a backend reads a sensitive database but sends only public data to ads, our graph still denies the path. That public-only case is evaluated offline against stipulated payload truth; we cannot inspect fields. Concurrent admissions shared an old snapshot in 39 of 40 recorded default trials; single-replica serialization reduced that to zero.”

**5:40–6:00 — Close.** “The contribution is an explainable, purpose-aware admission check for transitive Kubernetes data flows, with measured behavior on a real cluster and explicit limits. Thank you.”

## Two-minute question prep

- **Does it inspect data?** No. It checks declared possible paths. Actual transfers were tested separately with mock services.
- **Why a graph?** The mismatch can cross multiple workloads and Services; a direct mount-and-selector check misses those paths.
- **Can developers change the purpose to bypass the check?** Only the operator group can change sensitive and purpose annotations on PVCs and public Services.
- **What about simultaneous changes?** Default admission is per request and can race. `--serialize` works for a single webhook replica; a multi-replica deployment would need shared coordination.
- **How broad is coverage?** PVCs, Pods/Deployments, and selector-based Services in opted-in namespaces. Ingress, internet egress, and runtime data inspection are outside this implementation.
