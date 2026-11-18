# Architecture and design decisions

## 1. The model (proposal sections 2-3)

Policy: for every sensitive PVC `d` and every public Service `p` with `d ->* p` in the graph,
`purpose(d) == purpose(p)` (exact, case-sensitive). A public Service is type `LoadBalancer` or
`NodePort`.

**Nodes:** PVCs, workloads (Deployments through their pod template, and standalone Pods), Services.

| Edge | Direction | Created by | Label in messages |
|---|---|---|---|
| PVC -> workload | one way | workload mounts the PVC (`volumes[].persistentVolumeClaim`) | `mounted by` |
| Service -> workload | one way | Service selector matches the Pod labels | `routes to` |
| workload -> Service | one way | the same selector match (the reverse = response path) | `selected by` |
| workload -> Service | one way | workload declares `depends-on` | `depends on` |
| Service -> workload | one way | the same dependency (reverse) | `is depended on by` |

Service<->workload edges are two directed edges (requests and responses), as the proposal says.
PVC->workload is deliberately one-directional: the policy is about data leaving storage.

**Search:** BFS from each sensitive PVC with a visited set (cycles terminate), O(s(|V|+|E|)). BFS gives
a *shortest* path, which is the path shown in the rejection. Neighbours are sorted once, so paths
are deterministic. One violation is reported per `(source, endpoint)` pair.

## 2. Decision pipeline (`admission.py`)

```
AdmissionReview v1
  |- not CREATE/UPDATE, subresource, unsupported kind/group, exempt namespace -> allow (no API read)
  |- 1. operator guard      non-operator changed sensitive/purpose on a PVC or Service? -> deny
  |- 2. normalize object    malformed sensitive/purpose/depends-on, missing purpose...   -> deny (no API read)
  |- 3. read namespace      4 parallel LISTs: PVC, Pod, Service, Deployment
  |- 4. generated-Pod check Pod owned by a Deployment's ReplicaSet must carry the template's depends-on
  |- 5. graph(cluster + proposed object) -> BFS -> violations
  '- 6. deny if: own unresolved references, OR a violation that the *current* cluster does not already have
        any exception anywhere -> deny (fail closed), response always echoes the uid
```

Step 6 is the key semantic choice: **only violations *introduced* by the request block it.** A
violation that already exists in the cluster (it predates enforcement) is the audit's job
(`pfw audit`) and must not stop an unrelated change such as scaling a Deployment. It is surfaced as a
warning on the response instead. The baseline graph is only computed when a violation is found.

`Config.mode = audit` turns every denial into an allow + `[audit] would deny` warning, for a safe
roll-out ("existing resources will be audited before enforcement").

## 3. Decisions the proposal left open (all tested)

| Decision | Choice | Why |
|---|---|---|
| Who may write `purpose` on a **Service** | operators only (same guard as PVCs) | Proposal says operators approve "sensitivity and purposes"; otherwise a developer could make any public Service "match" by writing the annotation. Scenario `developer-forges-service-purpose-deny`. |
| Operator removes `sensitive` from a PVC | allowed | Operators are trusted; the change is still graph-checked. Developers are denied (old vs new compared). |
| `sensitive` values | exactly `"true"` / `"false"`, else deny | Fail closed: silently ignoring `"yes"` / unquoted YAML `true` would hide data. |
| Purpose syntax | one token `[A-Za-z0-9._-]{1,63}`, alphanumeric ends, no commas | Proposal: "single nonempty purpose". Exact case-sensitive equality. |
| Sensitive PVC without a valid purpose | deny; and if one pre-exists it matches nothing | Fail closed. |
| Unresolved PVC / Service reference | deny | Proposal section 3. Create Services first (they may select nothing), which also permits cyclic dependencies. |
| Cross-namespace `depends-on` | deny (`CROSS_NAMESPACE_REFERENCE`) | Out of scope, but silently ignoring the edge would mask exposure. |
| Unqualified `depends-on: db` | shorthand for the workload's own namespace | Convenience; qualified `ns/db` is what the proposal shows and what manifests/builders emit. |
| `depends-on` on the Deployment's own metadata | deny (`MISPLACED_DEPENDENCY`) | It is never copied to Pods; ignoring it would silently drop an edge. |
| Malformed `depends-on` (`a,,b`) | deny | Same fail-closed rule. Fully empty value = no dependencies. |
| Generated Pods | folded into their Deployment node; must carry the template's `depends-on` | Avoids duplicate paths; ownership is resolved by the ReplicaSet naming convention `<deployment>-<hash>` (heuristic, see limits). |
| Terminal Pods (`Succeeded`/`Failed`) | ignored | They no longer serve traffic. |
| DELETE, subresources | not enforced | Deleting cannot add a flow; `pods/status` etc. are not hooked. |
| Namespaces | opt-in via label `privacy.example.org/enforce=true`; webhook namespace never labelled | "Narrowly scoped"; cannot deadlock itself. Code also exempts `kube-system`, `kube-public`, `kube-node-lease`, `privacy-firewall`. |
| Baseline analyzer | no dependency edges, path limited to PVC -> workload -> Service | The proposal's baseline: "mounting workloads and their selecting public Services, ignoring dependency edges". It still runs the per-object metadata validation (including `depends-on` syntax), which makes the comparison conservative: it can only understate the firewall's advantage. |

## 4. Deviations from the proposal text

1. **No `kubernetes` Python package.** The proposal says "Python using the Kubernetes client". The webhook
   only needs four namespaced LISTs, so `kubeapi.py` uses `urllib` + in-cluster service-account credentials
   (pagination, rotating token, CA verification, bounded timeout). The runtime is stdlib-only, the image
   stays tiny and nothing heavy runs on a laptop. `ClusterState` is a one-method protocol, so the official
   client is a drop-in if wanted. Tested against a fake API server on loopback (not against kube-apiserver).
2. **Request-body exposure** is modelled as a sensitive workload declaring a dependency on a public Service
   (the dependency edge is bidirectional, so what it sends can reach that endpoint). Real payload inspection
   is out of scope.

## 5. Known limitations (documented, tested where possible)

| Limitation | Evidence |
|---|---|
| Declarations can be incomplete: an **undeclared** dependency is invisible | scenario `omitted-dependency-known-miss`; reported as the one false negative against ground truth |
| **Races:** two simultaneous requests each see the same snapshot and both pass | scenario `concurrent-updates-race`: both admitted, `pfw audit` finds the combined violation. Admission is per-request, not a transaction. |
| Generated-Pod owner is found by name heuristic, not by resolving ReplicaSet ownerReferences | `graph.generated_owner` |
| Per-request cost grows with namespace size (a namespace-wide LIST each time; no cache) | `docs/PROGRESS.md` benchmark; a TTL cache would trade staleness for latency |
| Out of scope by design: Ingress, host networking, Pod exposure, unmanaged storage, internet egress, selector-less Services, `externalIPs`, NetworkPolicy refinement, runtime tracking | proposal section 5 |
| A matching annotation does not prove the application uses data for that purpose | proposal section 2 |
