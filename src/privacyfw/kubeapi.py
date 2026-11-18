"""Minimal, dependency-free Kubernetes REST reader.

The webhook only ever needs four namespaced LIST calls (PVCs, Pods, Services, Deployments),
so we talk to the API server directly with ``urllib`` + the in-cluster service-account
credentials instead of pulling in the full ``kubernetes`` client (a large dependency tree
that makes the image and test environment heavier). The ``ClusterState`` protocol in
``state.py`` makes swapping in the official client trivial if we ever want it.
"""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"

# kind, API path template, apiVersion injected into list items (items omit kind/apiVersion)
RESOURCES = (
    ("PersistentVolumeClaim", "/api/v1/namespaces/{ns}/persistentvolumeclaims", "v1"),
    ("Pod", "/api/v1/namespaces/{ns}/pods", "v1"),
    ("Service", "/api/v1/namespaces/{ns}/services", "v1"),
    ("Deployment", "/apis/apps/v1/namespaces/{ns}/deployments", "apps/v1"),
)


class KubeApiError(RuntimeError):
    """Any failure talking to the API server. The webhook turns it into a fail-closed deny."""


class KubeApi:
    def __init__(
        self,
        base_url: str,
        token: Optional[str] = None,
        token_file: Optional[str] = None,
        ca_file: Optional[str] = None,
        timeout: float = 2.0,
        insecure_skip_verify: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._token_file = token_file
        self.timeout = timeout
        self._ssl: Optional[ssl.SSLContext] = None
        if self.base_url.startswith("https://"):
            if insecure_skip_verify:
                self._ssl = ssl._create_unverified_context()  # noqa: S323 - explicit opt-in
            else:
                self._ssl = ssl.create_default_context(cafile=ca_file)

    @classmethod
    def in_cluster(cls, timeout: float = 2.0) -> KubeApi:
        host = os.environ.get("KUBERNETES_SERVICE_HOST")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
        if not host:
            raise KubeApiError("not running in a cluster (KUBERNETES_SERVICE_HOST unset)")
        if ":" in host:  # IPv6
            host = f"[{host}]"
        return cls(
            f"https://{host}:{port}",
            token_file=f"{SA_DIR}/token",
            ca_file=f"{SA_DIR}/ca.crt",
            timeout=timeout,
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        token = self._token
        if self._token_file:  # re-read every call: projected tokens rotate
            try:
                with open(self._token_file, encoding="utf-8") as fh:
                    token = fh.read().strip()
            except OSError as exc:
                raise KubeApiError(f"cannot read token file: {exc}") from exc
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def get_json(self, path: str, params: Optional[dict[str, str]] = None) -> dict:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=self._ssl) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise KubeApiError(f"GET {path} -> HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise KubeApiError(f"GET {path} failed: {exc}") from exc

    def list_items(
        self, path: str, kind: str, api_version: str, page_size: int = 500
    ) -> list[dict]:
        items: list[dict] = []
        token = ""
        while True:
            params = {"limit": str(page_size)}
            if token:
                params["continue"] = token
            body = self.get_json(path, params)
            for item in body.get("items") or []:
                item.setdefault("kind", kind)
                item.setdefault("apiVersion", api_version)
                items.append(item)
            token = (body.get("metadata") or {}).get("continue") or ""
            if not token:
                return items


class KubeClusterState:
    """ClusterState backed by the API server. One parallel LIST per kind per request."""

    def __init__(self, api: KubeApi, parallel: bool = True) -> None:
        self.api = api
        self.parallel = parallel

    def list_namespace(self, namespace: str) -> list[dict]:
        if not namespace or "/" in namespace:
            raise KubeApiError(f"invalid namespace {namespace!r}")
        quoted = urllib.parse.quote(namespace, safe="")

        def fetch(entry: tuple[str, str, str]) -> list[dict]:
            kind, template, api_version = entry
            return self.api.list_items(template.format(ns=quoted), kind, api_version)

        if self.parallel:
            with ThreadPoolExecutor(max_workers=len(RESOURCES)) as pool:
                chunks = list(pool.map(fetch, RESOURCES))
        else:
            chunks = [fetch(entry) for entry in RESOURCES]
        return [obj for chunk in chunks for obj in chunk]
