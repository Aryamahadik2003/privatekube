"""Minimal, dependency-free Kubernetes REST reader.

The webhook only ever needs four namespaced LIST calls (PVCs, Pods, Services, Deployments),
so we talk to the API server directly with ``urllib`` + the in-cluster service-account
credentials instead of pulling in the full ``kubernetes`` client (a large dependency tree
that makes the image and test environment heavier). The ``ClusterState`` protocol in
``state.py`` makes swapping in the official client trivial if we ever want it.
"""

from __future__ import annotations

import http.client
import json
import os
import queue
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


class _ConnectionPool:
    """Keep-alive HTTP(S) connections to the API server.

    The first live Kind run showed the webhook paying a fresh TCP + TLS handshake for each of the
    four LISTs of every admission (urllib opens one connection per request). Reusing connections
    removes that cost; ``KubeApi(keepalive=False)`` keeps the old behaviour for A/B measurement.
    """

    def __init__(self, base_url: str, ctx: Optional[ssl.SSLContext], timeout: float,
                 size: int = 16) -> None:
        parts = urllib.parse.urlsplit(base_url)
        self.https = parts.scheme == "https"
        self.host = parts.hostname or ""
        self.port = parts.port or (443 if self.https else 80)
        self.prefix = parts.path.rstrip("/")
        self.ctx = ctx
        self.timeout = timeout
        self._idle: queue.LifoQueue[http.client.HTTPConnection] = queue.LifoQueue(maxsize=size)

    def _new(self) -> http.client.HTTPConnection:
        if self.https:
            return http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=self.ctx
            )
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def get(self, path_and_query: str, headers: dict[str, str]) -> tuple[int, bytes]:
        for attempt in (0, 1):
            try:
                conn = self._idle.get_nowait()
                reused = True
            except queue.Empty:
                conn, reused = self._new(), False
            try:
                conn.request("GET", self.prefix + path_and_query, headers=headers)
                resp = conn.getresponse()
                body = resp.read()
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError,
                    http.client.CannotSendRequest, http.client.ResponseNotReady):
                conn.close()
                if reused and attempt == 0:
                    continue  # stale idle connection: retry once on a fresh one
                raise
            except BaseException:
                conn.close()
                raise
            if resp.will_close:
                conn.close()
            else:
                try:
                    self._idle.put_nowait(conn)
                except queue.Full:
                    conn.close()
            return resp.status, body
        raise KubeApiError("unreachable")  # pragma: no cover


class KubeApi:
    def __init__(
        self,
        base_url: str,
        token: Optional[str] = None,
        token_file: Optional[str] = None,
        ca_file: Optional[str] = None,
        timeout: float = 2.0,
        insecure_skip_verify: bool = False,
        keepalive: bool = True,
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
        self._pool: Optional[_ConnectionPool] = (
            _ConnectionPool(self.base_url, self._ssl, timeout) if keepalive else None
        )

    @classmethod
    def in_cluster(cls, timeout: float = 2.0, keepalive: bool = True) -> KubeApi:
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
            keepalive=keepalive,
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
        if self._pool is not None:
            return self._get_json_pooled(path, params)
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

    def _get_json_pooled(self, path: str, params: Optional[dict[str, str]]) -> dict:
        assert self._pool is not None
        target = path + ("?" + urllib.parse.urlencode(params) if params else "")
        try:
            status, body = self._pool.get(target, self._headers())
            if status != 200:
                raise KubeApiError(f"GET {path} -> HTTP {status}")
            return json.loads(body)
        except KubeApiError:
            raise
        except (OSError, http.client.HTTPException, TimeoutError, ValueError) as exc:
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
        # one shared pool: spawning threads per admission request is measurable overhead
        self._executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="kube-list")

    def list_namespace(self, namespace: str) -> list[dict]:
        if not namespace or "/" in namespace:
            raise KubeApiError(f"invalid namespace {namespace!r}")
        quoted = urllib.parse.quote(namespace, safe="")

        def fetch(entry: tuple[str, str, str]) -> list[dict]:
            kind, template, api_version = entry
            return self.api.list_items(template.format(ns=quoted), kind, api_version)

        if self.parallel:
            chunks = list(self._executor.map(fetch, RESOURCES))
        else:
            chunks = [fetch(entry) for entry in RESOURCES]
        return [obj for chunk in chunks for obj in chunk]
