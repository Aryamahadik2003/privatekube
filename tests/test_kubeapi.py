"""KubeApi / KubeClusterState against a fake API server on loopback (no cluster needed)."""

import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from privacyfw import builders as b
from privacyfw.admission import AdmissionController
from privacyfw.kubeapi import KubeApi, KubeApiError, KubeClusterState
from privacyfw.models import Code

PATHS = {
    "persistentvolumeclaims": "PersistentVolumeClaim",
    "pods": "Pod",
    "services": "Service",
    "deployments": "Deployment",
}


class FakeApi:
    """Serves namespaced LIST endpoints like the real API server (items carry no kind)."""

    def __init__(self):
        self.objects: dict[str, list[dict]] = {}  # kind -> objects
        self.requests: list[tuple[str, dict, str]] = []
        self.fail_with: int | None = None
        self.delay_s = 0.0

    def add(self, *objs):
        for o in objs:
            self.objects.setdefault(o["kind"], []).append(o)

    def handler(self):
        api = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                url = urlparse(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                api.requests.append((url.path, query, self.headers.get("Authorization", "")))
                if api.delay_s:
                    time.sleep(api.delay_s)
                if api.fail_with:
                    self.send_response(api.fail_with)
                    self.end_headers()
                    return
                parts = url.path.strip("/").split("/")
                resource = parts[-1]
                ns = parts[parts.index("namespaces") + 1]
                kind = PATHS.get(resource)
                if kind is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                items = [
                    {k: v for k, v in o.items() if k not in ("kind", "apiVersion")}
                    for o in api.objects.get(kind, [])
                    if o["metadata"]["namespace"] == ns
                ]
                limit = int(query.get("limit", len(items) or 1))
                start = int(query.get("continue", 0))
                page = items[start:start + limit]
                meta = {}
                if start + limit < len(items):
                    meta["continue"] = str(start + limit)
                body = json.dumps({"items": page, "metadata": meta}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return H


@contextmanager
def fake_api():
    api = FakeApi()
    server = ThreadingHTTPServer(("127.0.0.1", 0), api.handler())
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    api.url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield api
    finally:
        server.shutdown()
        server.server_close()


def seed(api):
    api.add(
        b.pvc("patients", sensitive=True, purpose="medical"),
        b.deployment("db", pvcs=["patients"]),
        b.service("db", selects="db"),
        b.pvc("elsewhere", ns="other"),
    )


def test_list_namespace_returns_all_four_kinds_with_kind_injected_and_scoped_to_ns():
    with fake_api() as api:
        seed(api)
        api.add(b.pod("p1"))
        objs = KubeClusterState(KubeApi(api.url)).list_namespace("demo")
    assert sorted(o["kind"] for o in objs) == [
        "Deployment", "PersistentVolumeClaim", "Pod", "Service"]
    assert all(o["metadata"]["namespace"] == "demo" for o in objs)
    deployment = next(o for o in objs if o["kind"] == "Deployment")
    assert deployment["apiVersion"] == "apps/v1"


def test_pagination_follows_continue_tokens():
    with fake_api() as api:
        api.add(*[b.pvc(f"p{i}") for i in range(7)])
        items = KubeApi(api.url).list_items(
            "/api/v1/namespaces/demo/persistentvolumeclaims", "PersistentVolumeClaim", "v1",
            page_size=3)
        assert len(items) == 7
        assert [r[1].get("continue") for r in api.requests] == [None, "3", "6"]


def test_bearer_token_from_file_is_reread_every_call(tmp_path):
    token = tmp_path / "token"
    token.write_text("first\n")
    with fake_api() as api:
        client = KubeApi(api.url, token_file=str(token))
        client.get_json("/api/v1/namespaces/demo/pods")
        token.write_text("rotated\n")
        client.get_json("/api/v1/namespaces/demo/pods")
        assert [r[2] for r in api.requests] == ["Bearer first", "Bearer rotated"]


def test_sequential_and_parallel_reads_agree():
    with fake_api() as api:
        seed(api)
        par = KubeClusterState(KubeApi(api.url), parallel=True).list_namespace("demo")
        seq = KubeClusterState(KubeApi(api.url), parallel=False).list_namespace("demo")
    key = lambda o: (o["kind"], o["metadata"]["name"])  # noqa: E731
    assert sorted(map(key, par)) == sorted(map(key, seq))


def test_errors_are_wrapped_as_kubeapierror():
    with fake_api() as api:
        api.fail_with = 500
        with pytest.raises(KubeApiError, match="HTTP 500"):
            KubeApi(api.url).get_json("/api/v1/namespaces/demo/pods")
    with pytest.raises(KubeApiError):  # connection refused
        KubeApi("http://127.0.0.1:1", timeout=0.5).get_json("/x")
    with pytest.raises(KubeApiError, match="token"):
        KubeApi("http://127.0.0.1:1", token_file="/nonexistent/token").get_json("/x")


def test_timeouts_are_bounded():
    with fake_api() as api:
        api.delay_s = 1.0
        t0 = time.perf_counter()
        with pytest.raises(KubeApiError):
            KubeApi(api.url, timeout=0.2).get_json("/api/v1/namespaces/demo/pods")
        assert time.perf_counter() - t0 < 0.9


def test_invalid_namespace_is_rejected_before_any_request():
    with fake_api() as api:
        for bad in ("", "a/b"):
            with pytest.raises(KubeApiError):
                KubeClusterState(KubeApi(api.url)).list_namespace(bad)
        assert api.requests == []


def test_in_cluster_requires_service_host_and_uses_serviceaccount_files(monkeypatch, certs):
    from privacyfw import kubeapi

    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    with pytest.raises(KubeApiError):
        KubeApi.in_cluster()
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    monkeypatch.setattr(kubeapi, "SA_DIR", str(certs))  # stand-in for the mounted SA dir
    (certs / "token").write_text("sa-token\n")
    api = KubeApi.in_cluster()
    assert api.base_url == "https://10.96.0.1:443"
    assert api._headers()["Authorization"] == "Bearer sa-token"


def test_admission_over_the_real_reader_matches_in_memory_behaviour():
    with fake_api() as api:
        seed(api)
        controller = AdmissionController(KubeClusterState(KubeApi(api.url)))
        bad = b.admission_review(
            "CREATE", b.service("ads", type="LoadBalancer", selects="db", purpose="advertising"),
            actor="operator")
        out = controller.review(bad)
        assert out["response"]["allowed"] is False
        assert "demo/patients" in out["response"]["status"]["message"]
        good = b.admission_review(
            "CREATE", b.service("portal", type="LoadBalancer", selects="db", purpose="medical"),
            actor="operator")
        assert controller.review(good)["response"]["allowed"] is True
        # four parallel LISTs per evaluated request
        evaluated = len(api.requests)
        assert evaluated == 8


def test_api_outage_fails_closed_through_the_whole_stack():
    with fake_api() as api:
        api.fail_with = 503
        controller = AdmissionController(KubeClusterState(KubeApi(api.url)))
        out = controller.review(b.admission_review("CREATE", b.pvc("logs"), actor="developer"))
        assert out["response"]["allowed"] is False
        assert Code.INTERNAL_ERROR in out["response"]["status"]["message"]
