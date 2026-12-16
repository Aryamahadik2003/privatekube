#!/usr/bin/env bash
# Load a local image into Kind. Podman's archive path avoids Kind's image-name lookup.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source scripts/container_runtime.sh
pfw_select_container_runtime
image="${1:-localhost/privacyfw:dev}"
cluster="${2:-${PFW_KIND_CLUSTER:-pfw}}"
if [[ "$PFW_CONTAINER_RUNTIME" == podman ]]; then
  archive="$(mktemp "${TMPDIR:-/tmp}/pfw-kind-image.XXXXXX")"
  if ! podman save -o "$archive" "$image" ||
     ! kind load image-archive "$archive" --name "$cluster"; then
    rm -f "$archive"
    exit 1
  fi
  rm -f "$archive"
else
  kind load docker-image "$image" --name "$cluster"
fi
