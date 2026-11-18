"""Cluster-state sources.

The admission controller only needs ``list_namespace(namespace) -> list[dict]`` (raw
objects of the four supported kinds). ``InMemoryClusterState`` backs tests, the offline
CLI and benchmarks; ``kubeapi.KubeClusterState`` reads a real API server.
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterable
from typing import Optional, Protocol

from .models import SUPPORTED_KINDS


class ClusterState(Protocol):
    def list_namespace(self, namespace: str) -> list[dict]:
        """Return raw objects (PVCs, Pods, Services, Deployments) in ``namespace``.

        Callers treat the result as read-only."""
        ...


def object_key(obj: dict, default_namespace: Optional[str] = None) -> tuple[str, str, str]:
    meta = obj.get("metadata") or {}
    return (
        obj.get("kind", ""),
        meta.get("namespace") or default_namespace or "default",
        meta.get("name", ""),
    )


class InMemoryClusterState:
    def __init__(self, objects: Iterable[dict] = ()):
        self._objs: dict[tuple[str, str, str], dict] = {}
        self._lock = threading.RLock()
        for obj in objects:
            self.apply(obj)

    def apply(self, obj: dict, namespace: Optional[str] = None) -> None:
        if obj.get("kind") not in SUPPORTED_KINDS:
            return
        with self._lock:
            self._objs[object_key(obj, namespace)] = copy.deepcopy(obj)

    def delete(self, kind: str, namespace: str, name: str) -> None:
        with self._lock:
            self._objs.pop((kind, namespace, name), None)

    def get(self, kind: str, namespace: str, name: str) -> Optional[dict]:
        with self._lock:
            return self._objs.get((kind, namespace, name))

    def list_namespace(self, namespace: str) -> list[dict]:
        with self._lock:
            return [o for (_, ns, _), o in self._objs.items() if ns == namespace]

    def namespaces(self) -> list[str]:
        with self._lock:
            return sorted({ns for (_, ns, _) in self._objs})

    def all_objects(self) -> list[dict]:
        with self._lock:
            return list(self._objs.values())

    def clone(self) -> InMemoryClusterState:
        with self._lock:
            return InMemoryClusterState(self._objs.values())

    def __len__(self) -> int:
        return len(self._objs)
