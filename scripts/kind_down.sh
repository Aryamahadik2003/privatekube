#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source scripts/container_runtime.sh
pfw_select_container_runtime
kind delete cluster --name "${PFW_KIND_CLUSTER:-pfw}"
