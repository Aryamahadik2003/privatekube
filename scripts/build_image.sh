#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source scripts/container_runtime.sh
pfw_select_container_runtime
"$PFW_CONTAINER_RUNTIME" build -t localhost/privacyfw:dev .
