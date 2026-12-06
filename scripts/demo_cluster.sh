#!/usr/bin/env bash
# Needs the Kind cluster from kind_up.sh. Mirrors `pfw check` on a real cluster.
# Operators are simulated with impersonation: --as=alice --as-group=privacy-operators
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

OP=(--as=alice --as-group=privacy-operators)
DEV=(--as=bob --as-group=developers)

kubectl apply -f deploy/demo/00-namespace.yaml -f deploy/demo/01-rbac.yaml
echo "== operator creates the sensitive PVC and the approved public portal =="
kubectl apply "${OP[@]}" -f deploy/demo/safe/10-storage.yaml
kubectl apply "${DEV[@]}" -f deploy/demo/safe/20-db.yaml
kubectl apply "${DEV[@]}" -f deploy/demo/safe/30-backend.yaml
kubectl apply "${OP[@]}" -f deploy/demo/safe/40-portal.yaml
echo "== transitive mismatch: expect a rejection that names the full path =="
kubectl apply "${OP[@]}" -f deploy/demo/unsafe/10-ads-lb.yaml || true
echo "== developer tries to drop the sensitive annotation: expect a rejection =="
kubectl annotate "${DEV[@]}" pvc/patients -n demo privacy.example.org/sensitive- || true
