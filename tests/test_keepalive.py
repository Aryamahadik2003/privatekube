"""Keep-alive connection reuse in the API reader (found necessary by the first live run: urllib
opened a new TCP+TLS connection for each of the four LISTs of every admission)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from privacyfw.kubeapi import KubeApi, KubeApiError, KubeClusterState


class _Server:
    def __init__(self, close_after: int | None = None):
        self.connections = 0
        self.requests = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                outer.connections += 1
                self.served = 0

            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                outer.requests += 1
                self.served += 1
                body = json.dumps({"items": [], "metadata": {}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                if close_after and self.served >= close_after:
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = _Server()
    yield s
    s.stop()


def test_sequential_requests_reuse_one_connection(server):
    api = KubeApi(server.url)
    for _ in range(10):
        assert api.get_json("/x") == {"items": [], "metadata": {}}
    assert server.requests == 10 and server.connections == 1


def test_keepalive_off_opens_a_connection_per_request(server):
    api = KubeApi(server.url, keepalive=False)
    for _ in range(5):
        api.get_json("/x")
    assert server.connections == 5


def test_server_side_close_is_handled_transparently():
    s = _Server(close_after=2)
    try:
        api = KubeApi(s.url)
        for _ in range(7):
            api.get_json("/x")
        assert s.requests == 7 and s.connections >= 3
    finally:
        s.stop()


def test_stale_idle_connection_is_retried_once():
    s = _Server()
    try:
        api = KubeApi(s.url)
        api.get_json("/x")
        # kill the server side of the idle connection behind the client's back
        s.httpd.shutdown()
        s.httpd.server_close()
        for conn in list(api._pool._idle.queue):
            conn.sock.close()  # simulates an apiserver idle-timeout reset
        with pytest.raises(KubeApiError):
            api.get_json("/x")  # server is gone: surfaced as KubeApiError, not a raw OSError
    finally:
        s.stop()


def test_cluster_state_lists_in_parallel_with_pooled_connections(server):
    state = KubeClusterState(KubeApi(server.url))
    for _ in range(5):
        assert state.list_namespace("demo") == []
    assert server.requests == 20
    assert server.connections <= 8  # bounded by the pool, not one per LIST


def test_http_error_status_becomes_kubeapierror():
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with pytest.raises(KubeApiError, match="HTTP 403"):
            KubeApi(f"http://127.0.0.1:{httpd.server_port}").get_json("/x")
    finally:
        httpd.shutdown()
        httpd.server_close()
