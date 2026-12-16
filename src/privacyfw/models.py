"""Core data model: references, normalized resources, issues and violations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

PVC = "PersistentVolumeClaim"
POD = "Pod"
DEPLOYMENT = "Deployment"
SERVICE = "Service"
SUPPORTED_KINDS = (PVC, POD, DEPLOYMENT, SERVICE)
SHORT_KIND = {PVC: "pvc", POD: "pod", DEPLOYMENT: "deploy", SERVICE: "svc"}
LONG_KIND = {v: k for k, v in SHORT_KIND.items()}

# Services of these types are "public endpoints" in the policy (proposal section 3).
PUBLIC_SERVICE_TYPES = frozenset({"LoadBalancer", "NodePort"})


class Code:
    """Stable machine-readable reason codes (used in tests, logs and evaluation)."""

    INVALID_SENSITIVE = "INVALID_SENSITIVE_ANNOTATION"
    MISSING_PURPOSE = "MISSING_PURPOSE"
    INVALID_PURPOSE = "INVALID_PURPOSE"
    MALFORMED_DEPENDENCY = "MALFORMED_DEPENDENCY"
    MISPLACED_DEPENDENCY = "MISPLACED_DEPENDENCY"
    UNRESOLVED_SERVICE = "UNRESOLVED_SERVICE"
    UNRESOLVED_PVC = "UNRESOLVED_PVC"
    CROSS_NAMESPACE = "CROSS_NAMESPACE_REFERENCE"
    UNAUTHORIZED_METADATA = "UNAUTHORIZED_METADATA_CHANGE"
    GENERATED_POD_MISMATCH = "GENERATED_POD_ANNOTATION_MISMATCH"
    GENERATED_POD_TEMPLATE_MISMATCH = "GENERATED_POD_TEMPLATE_MISMATCH"
    MALFORMED_OBJECT = "MALFORMED_OBJECT"
    PURPOSE_MISMATCH = "PURPOSE_MISMATCH"
    MISSING_ENDPOINT_PURPOSE = "MISSING_ENDPOINT_PURPOSE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


@dataclass(frozen=True, order=True)
class Ref:
    """Identity of a namespaced object. Ordering is (kind, namespace, name) so graph
    traversal is deterministic."""

    kind: str
    namespace: str
    name: str

    def __str__(self) -> str:
        return f"{self.kind}/{self.namespace}/{self.name}"

    @property
    def short(self) -> str:
        return f"{SHORT_KIND.get(self.kind, self.kind)}/{self.name}"

    @property
    def qname(self) -> str:
        return f"{self.namespace}/{self.name}"


@dataclass(frozen=True)
class Issue:
    """A problem that makes a single resource unacceptable (bad metadata, unresolved
    reference, unauthorized change, ...)."""

    code: str
    ref: Ref
    message: str


@dataclass
class Resource:
    ref: Ref
    labels: dict[str, str] = field(default_factory=dict)
    annotations: dict[str, str] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class PVCResource(Resource):
    sensitive: bool = False
    purpose: Optional[str] = None


@dataclass
class Workload(Resource):
    """A Deployment (via its pod template) or a Pod."""

    pod_labels: dict[str, str] = field(default_factory=dict)
    pvc_claims: list[str] = field(default_factory=list)
    depends_on: list[tuple[str, str]] = field(default_factory=list)  # (namespace, service)
    controller_owner: Optional[tuple[str, str]] = None  # (kind, name) for generated Pods
    terminal: bool = False  # Pod already Succeeded/Failed: no longer serves traffic


@dataclass
class ServiceResource(Resource):
    service_type: str = "ClusterIP"
    selector: dict[str, str] = field(default_factory=dict)
    purpose: Optional[str] = None

    @property
    def is_public(self) -> bool:
        return self.service_type in PUBLIC_SERVICE_TYPES


@dataclass(frozen=True)
class Violation:
    """sensitive source d reaches public endpoint p with pi(d) != pi(p)."""

    source: Ref
    endpoint: Ref
    source_purpose: Optional[str]
    endpoint_purpose: Optional[str]
    endpoint_type: str
    path: tuple[Ref, ...]
    edge_labels: tuple[str, ...]

    @property
    def key(self) -> tuple[Ref, Ref]:
        return (self.source, self.endpoint)

    @property
    def code(self) -> str:
        if self.endpoint_purpose is None:
            return Code.MISSING_ENDPOINT_PURPOSE
        return Code.PURPOSE_MISMATCH

    @property
    def hops(self) -> int:
        return len(self.path) - 1
