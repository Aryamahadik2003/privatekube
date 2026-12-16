#!/usr/bin/env bash
# Rebuild the image, load it into Kind and restart the webhook (needs `make kind-up` first).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
CLUSTER="${PFW_KIND_CLUSTER:-pfw}"
CTX="kind-${CLUSTER}"
source scripts/container_runtime.sh
pfw_select_container_runtime
"$PFW_CONTAINER_RUNTIME" build -q -t localhost/privacyfw:dev . >/dev/null
scripts/load_image.sh localhost/privacyfw:dev "$CLUSTER"
kubectl --context "$CTX" -n privacy-firewall rollout restart deploy/pfw-webhook
kubectl --context "$CTX" -n privacy-firewall rollout status deploy/pfw-webhook --timeout=120s
