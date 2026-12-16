#!/usr/bin/env bash
# Brings up the demo cluster end to end (Docker or Podman + Kind).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

CLUSTER="${PFW_KIND_CLUSTER:-pfw}"
IMAGE="localhost/privacyfw:dev"
source scripts/container_runtime.sh
pfw_select_container_runtime

"$PFW_CONTAINER_RUNTIME" build -t "$IMAGE" .
kind get clusters | grep -qx "$CLUSTER" || kind create cluster --name "$CLUSTER" --config deploy/kind-config.yaml
scripts/load_image.sh "$IMAGE" "$CLUSTER"

scripts/gen_certs.sh deploy/certs
kubectl apply -f deploy/00-namespace.yaml
kubectl -n privacy-firewall create secret tls pfw-webhook-tls \
  --cert=deploy/certs/tls.crt --key=deploy/certs/tls.key --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f deploy/10-rbac.yaml -f deploy/20-webhook.yaml
kubectl apply -f deploy/demo/00-namespace.yaml -f deploy/demo/01-rbac.yaml
kubectl -n privacy-firewall rollout status deploy/pfw-webhook --timeout=120s
kubectl apply -f deploy/certs/30-validating-webhook.yaml
echo "webhook installed. Next: scripts/demo_cluster.sh"
