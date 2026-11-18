"""Turn raw Kubernetes objects (dicts) into normalized Resource records.

Only the fields the policy needs are read. Anything malformed becomes an Issue on the
resource rather than an exception, so one bad object in the cluster can never crash the
webhook.
"""

from __future__ import annotations

from typing import Any, Optional

from .annotations import (
    ANN_DEPENDS_ON,
    ANN_PURPOSE,
    ANN_SENSITIVE,
    parse_depends_on,
    parse_purpose,
    parse_sensitive,
)
from .models import (
    DEPLOYMENT,
    PVC,
    SERVICE,
    SUPPORTED_KINDS,
    Code,
    Issue,
    PVCResource,
    Ref,
    Resource,
    ServiceResource,
    Workload,
)

TERMINAL_POD_PHASES = frozenset({"Succeeded", "Failed"})


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _str_map(value: Any) -> dict[str, str]:
    """Labels/annotations as str->str. Non-string values are stringified so that, for
    example, an unquoted YAML ``true`` shows up as 'True' and is flagged as invalid."""
    if not isinstance(value, dict):
        return {}
    return {str(k): (v if isinstance(v, str) else str(v)) for k, v in value.items()}


def _claims(podspec: dict) -> list[str]:
    claims: list[str] = []
    for volume in podspec.get("volumes") or []:
        claim = _dict(_dict(volume).get("persistentVolumeClaim")).get("claimName")
        if isinstance(claim, str) and claim and claim not in claims:
            claims.append(claim)
    return claims


def normalize(
    obj: Any, default_namespace: Optional[str] = None, request_name: Optional[str] = None
) -> Optional[Resource]:
    """Normalize one object. Returns None for kinds the firewall does not model."""
    if not isinstance(obj, dict):
        return None
    kind = obj.get("kind")
    if kind not in SUPPORTED_KINDS:
        return None
    meta = _dict(obj.get("metadata"))
    namespace = meta.get("namespace") or default_namespace or "default"
    generate = meta.get("generateName")
    name = meta.get("name") or request_name or (f"{generate}<generated>" if generate else "")
    issues: list[Issue] = []
    if not name:
        name = "<unnamed>"
    ref = Ref(kind, namespace, name)
    if not isinstance(obj.get("metadata"), dict):
        issues.append(Issue(Code.MALFORMED_OBJECT, ref, "object has no metadata"))
    labels = _str_map(meta.get("labels"))
    annotations = _str_map(meta.get("annotations"))
    spec = _dict(obj.get("spec"))

    if kind == PVC:
        return _pvc(ref, labels, annotations, issues)
    if kind == SERVICE:
        return _service(ref, labels, annotations, spec, issues)
    return _workload(ref, obj, meta, labels, annotations, spec, issues)


def _pvc(ref: Ref, labels: dict, annotations: dict, issues: list[Issue]) -> PVCResource:
    sensitive, problems = parse_sensitive(annotations)
    purpose, purpose_problems = parse_purpose(annotations.get(ANN_PURPOSE))
    for p in [*problems, *purpose_problems]:
        issues.append(Issue(p.code, ref, p.message))
    if sensitive and ANN_PURPOSE not in annotations:
        issues.append(
            Issue(
                Code.MISSING_PURPOSE,
                ref,
                f"a sensitive PVC must declare exactly one non-empty {ANN_PURPOSE}",
            )
        )
    warnings: list[str] = []
    if not sensitive and ANN_PURPOSE in annotations and not problems:
        warnings.append(f"{ref.qname}: {ANN_PURPOSE} is ignored because the PVC is not sensitive")
    return PVCResource(
        ref=ref,
        labels=labels,
        annotations=annotations,
        issues=issues,
        warnings=warnings,
        sensitive=sensitive,
        purpose=purpose,
    )


def _service(
    ref: Ref, labels: dict, annotations: dict, spec: dict, issues: list[Issue]
) -> ServiceResource:
    purpose, problems = parse_purpose(annotations.get(ANN_PURPOSE))
    for p in problems:
        issues.append(Issue(p.code, ref, p.message))
    selector = _str_map(spec.get("selector"))
    stype = spec.get("type") if isinstance(spec.get("type"), str) else "ClusterIP"
    return ServiceResource(
        ref=ref,
        labels=labels,
        annotations=annotations,
        issues=issues,
        service_type=stype or "ClusterIP",
        selector=selector,
        purpose=purpose,
    )


def _workload(
    ref: Ref,
    obj: dict,
    meta: dict,
    labels: dict,
    annotations: dict,
    spec: dict,
    issues: list[Issue],
) -> Workload:
    owner: Optional[tuple[str, str]] = None
    terminal = False
    if ref.kind == DEPLOYMENT:
        template = _dict(spec.get("template"))
        tmeta = _dict(template.get("metadata"))
        pod_labels = _str_map(tmeta.get("labels"))
        pod_annotations = _str_map(tmeta.get("annotations"))
        podspec = _dict(template.get("spec"))
        # A depends-on on the Deployment object itself is never copied to Pods; silently
        # ignoring it would hide an edge, so make the mistake loud.
        on_object = annotations.get(ANN_DEPENDS_ON)
        if on_object is not None and pod_annotations.get(ANN_DEPENDS_ON) != on_object:
            issues.append(
                Issue(
                    Code.MISPLACED_DEPENDENCY,
                    ref,
                    f"{ANN_DEPENDS_ON} is set on the Deployment's own metadata, which is not "
                    "copied to Pods; move it to spec.template.metadata.annotations",
                )
            )
    else:  # Pod
        pod_labels = labels
        pod_annotations = annotations
        podspec = spec
        for ref_owner in meta.get("ownerReferences") or []:
            ref_owner = _dict(ref_owner)
            if ref_owner.get("controller") and ref_owner.get("kind") and ref_owner.get("name"):
                owner = (str(ref_owner["kind"]), str(ref_owner["name"]))
                break
        terminal = _dict(obj.get("status")).get("phase") in TERMINAL_POD_PHASES

    depends_on, problems = parse_depends_on(pod_annotations.get(ANN_DEPENDS_ON), ref.namespace)
    for p in problems:
        issues.append(Issue(p.code, ref, p.message))
    return Workload(
        ref=ref,
        labels=labels,
        annotations=annotations,
        issues=issues,
        pod_labels=pod_labels,
        pvc_claims=_claims(podspec),
        depends_on=depends_on,
        controller_owner=owner,
        terminal=terminal,
    )


# Re-exported for convenience in tests/tools.
__all__ = ["normalize", "ANN_SENSITIVE", "ANN_PURPOSE", "ANN_DEPENDS_ON"]
