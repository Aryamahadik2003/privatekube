"""Thin client for driving a *real* cluster in the live experiments (stdlib only).

Used by ``pfw live ...`` (replay / race / mock / bench). It talks to the kube-apiserver
directly with the admin credentials from the kubeconfig and can **impersonate** the two
personas of the demo, so the webhook sees realistic ``userInfo``:

    operator  alice  groups [privacy-operators]   (may set sensitivity / purpose)
    developer bob    groups [developers]          (may only write depends-on)
"""

from __future__ import annotations

import base64
import copy
import http.client
import json
import re
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

DEFAULT_CONTEXT = "kind-pfw"
WEBHOOK_NS = "privacy-firewall"
WEBHOOK_DEPLOY = "pfw-webhook"
ENFORCE_LABEL = "privacy.example.org/enforce"
BENCH_LABEL = "privacy.example.org/bench"

ACTORS = {
    "operator": ("alice", ["privacy-operators"]),
    "developer": ("bob", ["developers"]),
}

PATHS = {
    "Namespace": ("/api/v1", "namespaces", False),
    "PersistentVolumeClaim": ("/api/v1", "persistentvolumeclaims", True),
    "Pod": ("/api/v1", "pods", True),
    "Service": ("/api/v1", "services", True),
    "Deployment": ("/apis/apps/v1", "deployments", True),
}


class LiveError(RuntimeError):
    pass


@dataclass
class Response:
    status: int
    data: Any
    warnings: list[str] = field(default_factory=list)
    ms: float = 0.0

    @property
    def message(self) -> str:
        if isinstance(self.data, dict):
            return str(self.data.get("message") or "")
        return str(self.data or "")


@dataclass
class Outcome:
    """Result of one create/update as a persona, from the point of view of admission."""

    allowed: bool
    op: str  # CREATE | UPDATE | DELETE
    status: int
    message: str
    warnings: list[str]
    webhook_error: bool = False  # the webhook itself failed (not a policy denial)
    rbac_error: bool = False
    other_error: bool = False  # any other unexpected non-2xx (not-found, conflict, invalid...)
    ms: float = 0.0
    retries: int = 0  # harness retries after infrastructure-level webhook failures


def kubectl(*args: str, context: str = DEFAULT_CONTEXT, check: bool = True,
            input_text: Optional[str] = None, timeout: int = 180) -> str:
    cmd = ["kubectl", "--context", context, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, input=input_text, timeout=timeout)
    if check and proc.returncode != 0:
        raise LiveError(f"{' '.join(cmd)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


class KubeClient:
    """Persistent-connection REST client (one connection per thread)."""

    def __init__(self, context: str = DEFAULT_CONTEXT, timeout: float = 30.0) -> None:
        raw = kubectl("config", "view", "--raw", "--minify", "-o", "json", context=context)
        cfg = json.loads(raw)
        try:
            cluster = cfg["clusters"][0]["cluster"]
            user = cfg["users"][0]["user"]
        except (KeyError, IndexError) as exc:
            raise LiveError(f"context {context!r} not found in kubeconfig") from exc
        parts = urllib.parse.urlsplit(cluster["server"])
        self.context = context
        self.host, self.port = parts.hostname or "127.0.0.1", parts.port or 443
        self.timeout = timeout
        self._tmp = tempfile.TemporaryDirectory(prefix="pfw-live-")
        tmp = Path(self._tmp.name)

        def materialise(data_key: str, file_key: str, name: str, src: dict) -> Optional[str]:
            if src.get(data_key):
                path = tmp / name
                path.write_bytes(base64.b64decode(src[data_key]))
                path.chmod(0o600)
                return str(path)
            return src.get(file_key)

        ca = materialise("certificate-authority-data", "certificate-authority", "ca.crt", cluster)
        cert = materialise("client-certificate-data", "client-certificate", "tls.crt", user)
        key = materialise("client-key-data", "client-key", "tls.key", user)
        self._ctx = ssl.create_default_context(cafile=ca)
        self._token = user.get("token")
        if cert and key:
            self._ctx.load_cert_chain(cert, key)
        self._local = threading.local()

    # ------------------------------------------------------------------ transport

    def _conn(self) -> http.client.HTTPSConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=self._ctx
            )
            self._local.conn = conn
        return conn

    def _drop(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
        self._local.conn = None

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        params: Optional[dict[str, str]] = None,
        actor: Optional[str] = None,
        content_type: str = "application/json",
    ) -> Response:
        url = path + ("?" + urllib.parse.urlencode(params) if params else "")
        payload = None if body is None else json.dumps(body).encode()
        headers: list[tuple[str, str]] = [("Accept", "application/json")]
        if self._token:
            headers.append(("Authorization", f"Bearer {self._token}"))
        if actor:
            user, groups = ACTORS[actor]
            headers.append(("Impersonate-User", user))
            headers += [("Impersonate-Group", g) for g in groups]
        if payload is not None:
            headers += [("Content-Type", content_type), ("Content-Length", str(len(payload)))]
        for attempt in (0, 1):
            conn = self._conn()
            try:
                t0 = time.perf_counter()
                conn.putrequest(method, url, skip_accept_encoding=True)
                for k, v in headers:
                    conn.putheader(k, v)
                conn.endheaders(payload)
                resp = conn.getresponse()
                raw = resp.read()
                ms = (time.perf_counter() - t0) * 1000.0
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError,
                    http.client.CannotSendRequest, http.client.ResponseNotReady):
                self._drop()
                if attempt == 0:
                    continue
                raise
            except BaseException:
                self._drop()
                raise
            if resp.will_close:
                self._drop()
            try:
                data = json.loads(raw) if raw else None
            except ValueError:
                data = raw.decode("utf-8", "replace")
            warnings = [w for w in (resp.msg.get_all("Warning") or [])]
            return Response(resp.status, data, warnings, ms)
        raise LiveError("unreachable")  # pragma: no cover

    # ------------------------------------------------------------------ paths

    @staticmethod
    def collection(kind: str, namespace: Optional[str]) -> str:
        prefix, plural, namespaced = PATHS[kind]
        if namespaced:
            if not namespace:
                raise LiveError(f"{kind} needs a namespace")
            return f"{prefix}/namespaces/{namespace}/{plural}"
        return f"{prefix}/{plural}"

    def item(self, kind: str, namespace: Optional[str], name: str) -> str:
        return f"{self.collection(kind, namespace)}/{name}"

    # ------------------------------------------------------------------ namespaces

    def ensure_namespace(self, name: str, labels: Optional[dict[str, str]] = None) -> None:
        body = {"apiVersion": "v1", "kind": "Namespace",
                "metadata": {"name": name, "labels": labels or {}}}
        r = self.request("POST", "/api/v1/namespaces", body)
        if r.status == 409:
            self.patch_namespace_labels(name, labels or {})
        elif r.status not in (200, 201):
            raise LiveError(f"create namespace {name}: HTTP {r.status} {r.message}")

    def patch_namespace_labels(self, name: str, labels: dict[str, Optional[str]]) -> None:
        r = self.request(
            "PATCH", f"/api/v1/namespaces/{name}", {"metadata": {"labels": labels}},
            content_type="application/merge-patch+json",
        )
        if r.status != 200:
            raise LiveError(f"patch namespace {name}: HTTP {r.status} {r.message}")

    def bind_personas(self, namespace: str) -> None:
        """Give the two personas the demo ClusterRole in this namespace."""
        body = {
            "apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
            "metadata": {"name": "pfw-demo-editor", "namespace": namespace},
            "subjects": [
                {"kind": "Group", "name": "privacy-operators",
                 "apiGroup": "rbac.authorization.k8s.io"},
                {"kind": "Group", "name": "developers", "apiGroup": "rbac.authorization.k8s.io"},
            ],
            "roleRef": {"kind": "ClusterRole", "name": "pfw-demo-editor",
                        "apiGroup": "rbac.authorization.k8s.io"},
        }
        r = self.request(
            "POST",
            f"/apis/rbac.authorization.k8s.io/v1/namespaces/{namespace}/rolebindings", body,
        )
        if r.status not in (200, 201, 409):
            raise LiveError(f"rolebinding in {namespace}: HTTP {r.status} {r.message}")

    def delete_namespace(self, name: str) -> None:
        self.request("DELETE", f"/api/v1/namespaces/{name}")

    def namespace_gone(self, name: str) -> bool:
        return self.request("GET", f"/api/v1/namespaces/{name}").status == 404

    def wait_namespaces_gone(self, names: list[str], timeout: float = 180.0) -> bool:
        deadline = time.monotonic() + timeout
        pending = set(names)
        while pending and time.monotonic() < deadline:
            pending = {n for n in pending if not self.namespace_gone(n)}
            if pending:
                time.sleep(1.0)
        return not pending

    # ------------------------------------------------------------------ objects

    def list_objects(self, namespace: str) -> list[dict]:
        """Raw objects of the four modelled kinds (what the webhook itself reads)."""
        out: list[dict] = []
        for kind in ("PersistentVolumeClaim", "Pod", "Service", "Deployment"):
            token = ""
            while True:
                params = {"limit": "500"}
                if token:
                    params["continue"] = token
                r = self.request("GET", self.collection(kind, namespace), params=params)
                if r.status != 200:
                    raise LiveError(f"list {kind} in {namespace}: HTTP {r.status}")
                prefix = PATHS[kind][0]
                for it in r.data.get("items") or []:
                    it.setdefault("kind", kind)
                    it.setdefault("apiVersion", prefix.removeprefix("/api/").removeprefix(
                        "/apis/"))
                    out.append(it)
                token = (r.data.get("metadata") or {}).get("continue") or ""
                if not token:
                    break
        return out

    def get_object(self, kind: str, namespace: str, name: str, actor: Optional[str] = None
                   ) -> Optional[dict]:
        r = self.request("GET", self.item(kind, namespace, name), actor=actor)
        return r.data if r.status == 200 else None

    def apply(self, obj: dict, actor: str = "operator", dry_run: bool = False,
              barrier: Optional[threading.Barrier] = None, retries: int = 2) -> Outcome:
        """``kubectl apply``-like create-or-replace as a persona; classify the admission result.

        ``barrier`` (race tests) releases several callers at the same instant, after their GET.
        Infrastructure-level webhook failures (e.g. a connection reset because the webhook pod
        was just restarted) are retried up to ``retries`` times and counted in ``Outcome.retries``;
        policy denials and every other result are returned as they are, never retried."""
        out = self._apply_once(obj, actor, dry_run, barrier)
        used = 0
        while out.webhook_error and used < retries:
            used += 1
            time.sleep(1.0)
            out = self._apply_once(obj, actor, dry_run, None)
        out.retries = used
        return out

    def _apply_once(self, obj: dict, actor: str, dry_run: bool,
                    barrier: Optional[threading.Barrier]) -> Outcome:
        kind = obj["kind"]
        ns = obj["metadata"].get("namespace")
        name = obj["metadata"]["name"]
        params = {"dryRun": "All"} if dry_run else None
        existing = self.get_object(kind, ns, name)
        if barrier is not None:
            barrier.wait(timeout=30)
        if existing is None:
            op = "CREATE"
            r = self.request("POST", self.collection(kind, ns), obj, params=params, actor=actor)
        else:
            op = "UPDATE"
            for _ in range(3):  # retry on resourceVersion conflicts from controllers
                merged = merge_for_update(existing, obj)
                r = self.request("PUT", self.item(kind, ns, name), merged, params=params,
                                 actor=actor)
                if r.status != 409:
                    break
                existing = self.get_object(kind, ns, name) or existing
            if r.status == 404:  # e.g. a Pod garbage-collected since our GET: create it instead
                op = "CREATE"
                r = self.request("POST", self.collection(kind, ns), obj, params=params,
                                 actor=actor)
        return classify(r, op)

    def delete(self, kind: str, namespace: str, name: str, actor: str = "operator") -> Outcome:
        r = self.request("DELETE", self.item(kind, namespace, name), actor=actor)
        return classify(r, "DELETE")

    def apiserver_version(self) -> str:
        r = self.request("GET", "/version")
        return (r.data or {}).get("gitVersion", "unknown") if r.status == 200 else "unknown"

    # ------------------------------------------------------------------ webhook control

    def wait_for_all_pods_running(self, namespace: str, expected: int,
                                  timeout: float = 240.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            r = self.request("GET", self.collection("Pod", namespace))
            items = (r.data or {}).get("items") or []
            running = sum(1 for p in items if _pod_ready(p))
            if running >= expected:
                return True
            time.sleep(1.0)
        return False


# ---------------------------------------------------------------------------- helpers


def _pod_ready(pod: dict) -> bool:
    status = pod.get("status") or {}
    if status.get("phase") != "Running":
        return False
    return any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in status.get("conditions") or [])


def classify(r: Response, op: str) -> Outcome:
    msg = r.message
    ok = r.status in (200, 201, 202)
    denied_by_webhook = r.status == 403 and "denied the request" in msg
    webhook_error = (not ok) and ("failed calling webhook" in msg or r.status >= 500)
    rbac = r.status == 403 and not denied_by_webhook
    # the API prefixes the message with: admission webhook "<name>" denied the request: <text>
    text = msg.split("denied the request:", 1)[1].strip() if denied_by_webhook else msg
    other = (not ok) and not (denied_by_webhook or webhook_error or rbac)
    return Outcome(ok, op, r.status, text, r.warnings, webhook_error, rbac, other, r.ms)


def merge_for_update(existing: dict, desired: dict) -> dict:
    """Build the PUT body that makes ``existing`` look like ``desired`` the way ``kubectl apply``
    would: annotations/labels are replaced (so removals are real removals) while server-set
    fields that are immutable or required on update are kept."""
    kind = desired["kind"]
    out = copy.deepcopy(existing)
    out.pop("status", None)
    meta = out.setdefault("metadata", {})
    dmeta = desired.get("metadata") or {}
    for key in ("annotations", "labels"):
        if dmeta.get(key):
            meta[key] = copy.deepcopy(dmeta[key])
        else:
            meta.pop(key, None)
    if kind == "Deployment":
        out["spec"] = copy.deepcopy(desired["spec"])
    elif kind == "Service":
        spec = out["spec"]
        dspec = desired["spec"]
        spec["type"] = dspec.get("type", "ClusterIP")
        spec["selector"] = copy.deepcopy(dspec.get("selector") or {})
        if spec["type"] == "ClusterIP":
            spec.pop("allocateLoadBalancerNodePorts", None)
        spec["ports"] = copy.deepcopy(dspec["ports"])
    # PersistentVolumeClaim / Pod: spec is immutable after creation -> keep the live one
    return out


def retarget(obj: Any, old_ns: str, new_ns: str) -> Any:
    """Deep-copy ``obj`` replacing namespace ``old_ns`` by ``new_ns`` (metadata.namespace and
    ``ns/name`` qualified references inside annotations)."""
    pattern = re.compile(rf"(^|,)\s*{re.escape(old_ns)}/")

    def walk(node: Any, key: str = "") -> Any:
        if isinstance(node, dict):
            return {k: walk(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, key) for v in node]
        if isinstance(node, str):
            if key == "namespace" and node == old_ns:
                return new_ns
            if "/" in node and pattern.search(node):
                return pattern.sub(lambda m: f"{m.group(1)}{new_ns}/", node)
        return node

    return walk(obj)


def harden_for_fast_teardown(obj: dict) -> dict:
    """Pods in the experiments only need to exist: no grace period, so namespaces delete fast."""
    kind = obj.get("kind")
    if kind == "Deployment":
        obj["spec"]["template"]["spec"]["terminationGracePeriodSeconds"] = 0
    elif kind == "Pod":
        obj["spec"]["terminationGracePeriodSeconds"] = 0
    return obj


# ---------------------------------------------------------------------------- webhook ops


def set_webhook_env(env: dict[str, Optional[str]], context: str = DEFAULT_CONTEXT,
                    timeout: int = 180) -> None:
    """Change the webhook Deployment's environment (``None`` unsets) and wait for the rollout."""
    args = [f"{k}={v}" if v is not None else f"{k}-" for k, v in env.items()]
    kubectl("-n", WEBHOOK_NS, "set", "env", f"deploy/{WEBHOOK_DEPLOY}", *args, context=context)
    kubectl("-n", WEBHOOK_NS, "rollout", "status", f"deploy/{WEBHOOK_DEPLOY}",
            f"--timeout={timeout}s", context=context, timeout=timeout + 30)
    time.sleep(3.0)  # let the old pod drain and the Service endpoints settle


def webhook_env(context: str = DEFAULT_CONTEXT) -> dict[str, str]:
    raw = kubectl("-n", WEBHOOK_NS, "get", f"deploy/{WEBHOOK_DEPLOY}", "-o",
                  "jsonpath={.spec.template.spec.containers[0].env}", context=context)
    return {e["name"]: e.get("value", "") for e in json.loads(raw or "[]")}


def webhook_logs(since: str, context: str = DEFAULT_CONTEXT) -> list[dict]:
    """Structured admission log lines (JSON) since an RFC3339 timestamp."""
    text = kubectl("-n", WEBHOOK_NS, "logs", f"deploy/{WEBHOOK_DEPLOY}", f"--since-time={since}",
                   context=context, timeout=120)
    events = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{") and '"event": "admission"' in line:
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    return events


def rfc3339_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 1))
