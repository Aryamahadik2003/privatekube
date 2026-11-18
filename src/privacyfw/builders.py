"""Manifest builders and AdmissionReview synthesis.

Used by the scenario corpus (compact YAML shorthand -> real Kubernetes manifests), the
synthetic benchmark topologies and the tests. Everything produced here is plain
Kubernetes-shaped dicts, so ``pfw eval --dump-manifests`` can export them as real YAML.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from typing import Any, Optional

from .annotations import ANN_DEPENDS_ON, ANN_PURPOSE, ANN_SENSITIVE

DEFAULT_NS = "demo"
PAUSE_IMAGE = "registry.k8s.io/pause:3.9"

GVK = {
    "PersistentVolumeClaim": ("", "v1", "persistentvolumeclaims"),
    "Pod": ("", "v1", "pods"),
    "Service": ("", "v1", "services"),
    "Deployment": ("apps", "v1", "deployments"),
}

ACTORS = {
    "operator": {
        "username": "operator@example.org",
        "groups": ["privacy-operators", "system:authenticated"],
    },
    "developer": {
        "username": "dev@example.org",
        "groups": ["developers", "system:authenticated"],
    },
}

_uid = itertools.count(1)


def _flag(value: Any) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


def _qualify(entry: str, ns: str) -> str:
    return entry if "/" in entry else f"{ns}/{entry}"


def _meta(name: str, ns: str, annotations: Optional[dict] = None, labels: Optional[dict] = None):
    meta: dict[str, Any] = {"name": name, "namespace": ns}
    if labels:
        meta["labels"] = dict(labels)
    if annotations:
        meta["annotations"] = dict(annotations)
    return meta


def pvc(
    name: str,
    ns: str = DEFAULT_NS,
    sensitive: Any = None,
    purpose: Optional[str] = None,
    annotations: Optional[dict] = None,
) -> dict:
    ann = dict(annotations or {})
    if sensitive is not None:
        ann[ANN_SENSITIVE] = _flag(sensitive)
    if purpose is not None:
        ann[ANN_PURPOSE] = purpose
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": _meta(name, ns, ann),
        "spec": {
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": "1Gi"}},
        },
    }


def _podspec(name: str, pvcs: Iterable[str]) -> dict:
    spec: dict[str, Any] = {"containers": [{"name": name, "image": PAUSE_IMAGE}]}
    volumes = [
        {"name": f"vol-{i}", "persistentVolumeClaim": {"claimName": claim}}
        for i, claim in enumerate(pvcs)
    ]
    if volumes:
        spec["volumes"] = volumes
    return spec


def _depends(depends_on: Optional[Iterable[str]], raw: Optional[str], ns: str) -> Optional[str]:
    if raw is not None:
        return raw
    if depends_on:
        return ",".join(_qualify(d, ns) for d in depends_on)
    return None


def deployment(
    name: str,
    ns: str = DEFAULT_NS,
    labels: Optional[dict] = None,
    pvcs: Iterable[str] = (),
    depends_on: Optional[Iterable[str]] = None,
    depends_on_raw: Optional[str] = None,
    template_annotations: Optional[dict] = None,
    meta_annotations: Optional[dict] = None,
    replicas: int = 1,
) -> dict:
    labels = dict(labels) if labels is not None else {"app": name}
    t_ann = dict(template_annotations or {})
    dep = _depends(depends_on, depends_on_raw, ns)
    if dep is not None:
        t_ann[ANN_DEPENDS_ON] = dep
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": _meta(name, ns, meta_annotations),
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": dict(labels)},
            "template": {
                "metadata": _meta_template(labels, t_ann),
                "spec": _podspec(name, pvcs),
            },
        },
    }


def _meta_template(labels: dict, annotations: dict) -> dict:
    meta: dict[str, Any] = {"labels": dict(labels)}
    if annotations:
        meta["annotations"] = dict(annotations)
    return meta


def pod(
    name: str,
    ns: str = DEFAULT_NS,
    labels: Optional[dict] = None,
    pvcs: Iterable[str] = (),
    depends_on: Optional[Iterable[str]] = None,
    depends_on_raw: Optional[str] = None,
    annotations: Optional[dict] = None,
    owner_replicaset: Optional[str] = None,
    phase: Optional[str] = None,
) -> dict:
    labels = dict(labels) if labels is not None else {"app": name}
    ann = dict(annotations or {})
    dep = _depends(depends_on, depends_on_raw, ns)
    if dep is not None:
        ann[ANN_DEPENDS_ON] = dep
    meta = _meta(name, ns, ann, labels)
    if owner_replicaset:
        meta["ownerReferences"] = [
            {
                "apiVersion": "apps/v1",
                "kind": "ReplicaSet",
                "name": owner_replicaset,
                "uid": "00000000-0000-0000-0000-000000000000",
                "controller": True,
                "blockOwnerDeletion": True,
            }
        ]
    obj: dict[str, Any] = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": meta,
        "spec": _podspec(name, pvcs),
    }
    if phase:
        obj["status"] = {"phase": phase}
    return obj


def service(
    name: str,
    ns: str = DEFAULT_NS,
    type: str = "ClusterIP",  # noqa: A002 - mirrors the Kubernetes field name
    selects: Optional[str] = None,
    selector: Optional[dict] = None,
    purpose: Optional[str] = None,
    annotations: Optional[dict] = None,
    port: int = 80,
) -> dict:
    ann = dict(annotations or {})
    if purpose is not None:
        ann[ANN_PURPOSE] = purpose
    if selector is None:
        selector = {"app": selects or name}
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": _meta(name, ns, ann),
        "spec": {
            "type": type,
            "selector": dict(selector),
            "ports": [{"port": port, "targetPort": port}],
        },
    }


_BUILDERS = {"pvc": pvc, "deploy": deployment, "pod": pod, "svc": service}


def expand(item: dict, default_ns: str = DEFAULT_NS) -> dict:
    """Expand one scenario shorthand item (``{pvc: {...}}`` etc.) into a manifest.
    ``{raw: {...}}`` passes a literal manifest through."""
    if len(item) != 1:
        raise ValueError(f"shorthand item must have exactly one key, got {sorted(item)}")
    (key, args), = item.items()
    if key == "raw":
        return dict(args)
    if key not in _BUILDERS:
        raise ValueError(f"unknown shorthand {key!r}; expected one of {sorted(_BUILDERS)} or raw")
    kwargs = dict(args)
    kwargs.setdefault("ns", default_ns)
    return _BUILDERS[key](**kwargs)


def admission_review(
    operation: str,
    obj: dict,
    old: Optional[dict] = None,
    actor: str = "developer",
    uid: Optional[str] = None,
    namespace: Optional[str] = None,
) -> dict:
    kind = obj["kind"]
    group, version, resource = GVK[kind]
    meta = obj.get("metadata", {})
    return {
        "apiVersion": "admission.k8s.io/v1",
        "kind": "AdmissionReview",
        "request": {
            "uid": uid or f"uid-{next(_uid):06d}",
            "kind": {"group": group, "version": version, "kind": kind},
            "resource": {"group": group, "version": version, "resource": resource},
            "operation": operation,
            "name": meta.get("name"),
            "namespace": namespace or meta.get("namespace"),
            "userInfo": dict(ACTORS[actor]),
            "object": obj,
            "oldObject": old,
            "dryRun": False,
        },
    }
