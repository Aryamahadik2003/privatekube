#!/usr/bin/env bash
# Source this file before using Kind. PFW_CONTAINER_RUNTIME overrides auto-detection.

pfw_select_container_runtime() {
  local runtime="${PFW_CONTAINER_RUNTIME:-}"
  if [[ -z "$runtime" ]]; then
    if [[ "${KIND_EXPERIMENTAL_PROVIDER:-}" == "podman" ]]; then
      runtime=podman
    elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
      runtime=docker
    elif command -v podman >/dev/null 2>&1 && podman info >/dev/null 2>&1; then
      runtime=podman
    else
      echo 'No running Docker or Podman engine found. Start Podman machine or Docker, then retry.' >&2
      return 1
    fi
  fi
  if [[ "$runtime" != docker && "$runtime" != podman ]]; then
    echo "PFW_CONTAINER_RUNTIME must be docker or podman (got: $runtime)" >&2
    return 1
  fi
  if ! command -v "$runtime" >/dev/null 2>&1 || ! "$runtime" info >/dev/null 2>&1; then
    echo "$runtime is unavailable. Start its engine and retry." >&2
    return 1
  fi
  export PFW_CONTAINER_RUNTIME="$runtime"
  if [[ "$runtime" == podman ]]; then
    export KIND_EXPERIMENTAL_PROVIDER=podman
  elif [[ "${KIND_EXPERIMENTAL_PROVIDER:-}" == podman ]]; then
    echo 'KIND_EXPERIMENTAL_PROVIDER=podman conflicts with PFW_CONTAINER_RUNTIME=docker' >&2
    return 1
  fi
}
