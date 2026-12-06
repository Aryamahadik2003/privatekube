#!/usr/bin/env bash
# Live RQ2 campaign on Kind (needs `make kind-up`). Takes ~1 hour; do not run other cluster work
# meanwhile, it would perturb the measurements.
#   1. 2x2 ablation at 10/50/100 services: {legacy wire, fixed wire} x {no keep-alive, keep-alive}
#      (500m CPU limit), then the shipped build with a 2-CPU limit
#   2. the one-factor-at-a-time sweep (density, path length, source count) with the final build
# Protocol from the proposal: 20 warm-up + 100 measured requests per condition, 3 runs.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PY="${PY:-.venv/bin/python}"
OUT="${OUT:-results/live}"
GRID_FINAL="${GRID_FINAL:-ofat}"
export PYTHONPATH=src

run() { # variant legacy_wire keepalive grid
  echo "=== $(date +%H:%M:%S) variant=$1 legacy_wire=$2 keepalive=$3 grid=$4"
  "$PY" -m privacyfw live --out "$OUT" bench --grid "$4" --sizes 10 50 100 --variant "$1" \
    --env PFW_SERIALIZE=0 PFW_LEGACY_WIRE="$2" PFW_API_KEEPALIVE="$3"
}

limit() { # the shipped manifest uses 2 CPUs; the first four builds were measured with 500m
  kubectl --context "${CTX:-kind-pfw}" -n privacy-firewall set resources deploy/pfw-webhook \
    --limits="cpu=$1,memory=256Mi" --requests=cpu=50m,memory=64Mi >/dev/null
  kubectl --context "${CTX:-kind-pfw}" -n privacy-firewall rollout status deploy/pfw-webhook --timeout=120s >/dev/null
  sleep 5
}

limit 500m
run ablation-legacy          1 0 sizes
run ablation-keepalive-only  1 1 sizes
run ablation-nodelay-only    0 0 sizes
run ablation-both            0 1 sizes
limit 2
run final                    0 1 "$GRID_FINAL"
echo "=== $(date +%H:%M:%S) campaign finished"
