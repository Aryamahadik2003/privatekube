import http.client
import json
import socket
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from helpers import apply_all
from privacyfw import builders as b
from privacyfw.admission import AdmissionController
from privacyfw.server import MAX_BODY_BYTES, make_server
from privacyfw.state import InMemoryClusterState


@contextmanager
def running(controller, certfile=None, keyfile=None):
    server = make_server(controller, "127.0.0.1", 0, certfile, keyfile)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def post(port, body, ctype="application/json", path="/validate", conn=None):
    conn = conn or http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    data = body if isinstance(body, (bytes, str)) else json.dumps(body)
    conn.request("POST", path, data, {"Content-Type": ctype})
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read() or b"null")


@pytest.fixture
def seeded():
    state = InMemoryClusterState()
    c = AdmissionController(state)
    apply_all(c, [b.pvc("patients", sensitive=True, purpose="medical"),
                  b.deployment("db", pvcs=["patients"])])
    return c


def test_validate_allow_and_deny_over_http(seeded):
    with running(seeded) as port:
        ok = b.admission_review("CREATE", b.service("portal", type="LoadBalancer", selects="db",
                                                    purpose="medical"), actor="operator")
        status, body = post(port, ok)
        assert status == 200 and body["response"]["allowed"] is True
        assert body["response"]["uid"] == ok["request"]["uid"]

        bad = b.admission_review("CREATE", b.service("ads", type="LoadBalancer", selects="db",
                                                     purpose="advertising"), actor="operator")
        status, body = post(port, bad)
        assert status == 200 and body["response"]["allowed"] is False
        assert "advertising" in body["response"]["status"]["message"]


def test_health_stats_and_unknown_paths(seeded):
    with running(seeded) as port:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        for path in ("/healthz", "/readyz"):
            conn.request("GET", path)
            r = conn.getresponse()
            assert r.status == 200 and json.loads(r.read()) == {"status": "ok"}
        conn.request("GET", "/stats")
        r = conn.getresponse()
        assert r.status == 200 and "counts" in json.loads(r.read())
        conn.request("GET", "/nope")
        r = conn.getresponse()
        r.read()
        assert r.status == 404
        assert post(port, {}, path="/other")[0] == 404


def test_keep_alive_connection_is_reused(seeded):
    with running(seeded) as port:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        for _ in range(3):
            review = b.admission_review("CREATE", b.pvc("logs"), actor="developer")
            status, body = post(port, review, conn=conn)
            assert status == 200 and body["response"]["allowed"] is True


@pytest.mark.parametrize(
    "body,ctype,expected",
    [
        ("{not json", "application/json", 400),
        ("{}", "application/json", 400),                       # not an AdmissionReview
        ('{"request": "x"}', "application/json", 400),
        ("{}", "text/plain", 415),
    ],
)
def test_malformed_requests_get_4xx_not_500(seeded, body, ctype, expected):
    with running(seeded) as port:
        assert post(port, body, ctype)[0] == expected
        # and the server is still healthy afterwards
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/healthz")
        assert conn.getresponse().status == 200


def test_oversized_and_unframed_bodies_are_refused(seeded):
    with running(seeded) as port:
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        s.sendall(
            f"POST /validate HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            f"Content-Length: {MAX_BODY_BYTES + 1}\r\n\r\n".encode()
        )
        assert b" 413 " in s.recv(4096).split(b"\r\n")[0] + b" "
        s.close()
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        s.sendall(b"POST /validate HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n\r\n")
        assert b" 411 " in s.recv(4096).split(b"\r\n")[0] + b" "
        s.close()


def test_concurrent_requests_all_get_correct_independent_answers(seeded):
    with running(seeded) as port:
        def one(i):
            if i % 2:
                obj = b.service(f"ads{i}", type="LoadBalancer", selects="db", purpose="advertising")
            else:
                obj = b.service(f"ok{i}", type="LoadBalancer", selects="db", purpose="medical")
            review = b.admission_review("CREATE", obj, actor="operator")
            status, body = post(port, review)
            return i, status, body["response"]["allowed"], body["response"]["uid"], \
                review["request"]["uid"]

        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(one, range(64)))
    for i, status, allowed, uid, expected_uid in results:
        assert status == 200 and uid == expected_uid
        assert allowed is (i % 2 == 0)


def test_tls_server_with_generated_certs(seeded, certs):
    with running(seeded, str(certs / "tls.crt"), str(certs / "tls.key")) as port:
        trusted = ssl.create_default_context(cafile=str(certs / "ca.crt"))
        conn = http.client.HTTPSConnection("localhost", port, context=trusted, timeout=5)
        review = b.admission_review("CREATE", b.pvc("logs"), actor="developer")
        conn.request("POST", "/validate", json.dumps(review), {"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 200 and json.loads(resp.read())["response"]["allowed"] is True

        # service DNS name from the SAN list verifies too (what kube-apiserver will use)
        ctx = ssl.create_default_context(cafile=str(certs / "ca.crt"))
        raw = socket.create_connection(("127.0.0.1", port), timeout=5)
        tls = ctx.wrap_socket(raw, server_hostname="pfw-webhook.privacy-firewall.svc")
        assert tls.version() in ("TLSv1.2", "TLSv1.3")
        tls.close()


def test_tls_untrusted_and_plaintext_clients_cannot_talk_to_the_server(seeded, certs):
    with running(seeded, str(certs / "tls.crt"), str(certs / "tls.key")) as port:
        with pytest.raises(ssl.SSLError):
            ctx = ssl.create_default_context()  # system roots: our CA is not there
            ctx.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5),
                            server_hostname="localhost")
        plain = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        with pytest.raises((http.client.HTTPException, ConnectionError, OSError)):
            plain.request("GET", "/healthz")
            plain.getresponse().read()
        # failed handshakes must not take the server down
        trusted = ssl.create_default_context(cafile=str(certs / "ca.crt"))
        conn = http.client.HTTPSConnection("localhost", port, context=trusted, timeout=5)
        conn.request("GET", "/healthz")
        assert conn.getresponse().status == 200


def test_validate_accepts_query_string_like_the_real_apiserver(seeded):
    """kube-apiserver POSTs /validate?timeout=5s; this was a 404 on the first live Kind run."""
    with running(seeded) as port:
        ok = b.admission_review("CREATE", b.service("portal", type="LoadBalancer", selects="db",
                                                    purpose="medical"), actor="operator")
        status, body = post(port, ok, path="/validate?timeout=5s")
        assert status == 200 and body["response"]["allowed"] is True
        status, _ = post(port, ok, path="/other?x=/validate")
        assert status == 404
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/healthz?probe=1")
        assert conn.getresponse().status == 200


def test_allow_only_endpoint_is_off_by_default_and_always_allows_when_enabled(seeded):
    bad = b.admission_review("CREATE", b.service("ads", type="LoadBalancer", selects="db",
                                                 purpose="advertising"), actor="operator")
    with running(seeded) as port:
        status, _ = post(port, bad, path="/allow")
        assert status == 404
    server = make_server(seeded, "127.0.0.1", 0, bench_endpoints=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = post(server.server_port, bad, path="/allow")
        assert status == 200 and body["response"]["allowed"] is True
        assert body["response"]["uid"] == bad["request"]["uid"]
        status, _ = post(server.server_port, {"nope": 1}, path="/allow")
        assert status == 400
        status, body = post(server.server_port, bad)  # the real endpoint still denies
        assert body["response"]["allowed"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_draining_fails_readiness_and_asks_clients_to_reconnect(seeded):
    server = make_server(seeded, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("GET", "/readyz")
        r = conn.getresponse()
        r.read()
        assert r.status == 200 and r.getheader("Connection") != "close"
        server.draining.set()
        conn.request("GET", "/readyz")
        r = conn.getresponse()
        r.read()
        assert r.status == 503 and r.getheader("Connection") == "close"
        conn2 = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn2.request("GET", "/healthz")  # liveness stays green while draining
        r2 = conn2.getresponse()
        r2.read()
        assert r2.status == 200 and r2.getheader("Connection") == "close"
        ok = b.admission_review("CREATE", b.service("portal", type="LoadBalancer", selects="db",
                                                    purpose="medical"), actor="operator")
        status, body = post(server.server_port, ok)  # in-flight work is still served
        assert status == 200 and body["response"]["allowed"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_handler_sends_headers_and_body_in_one_segment_by_default(seeded):
    """Regression for the ~45 ms Nagle/delayed-ACK stall found by the live RQ2 run."""
    from privacyfw.server import _Handler

    assert _Handler.wbufsize == -1 and _Handler.nodelay is True
    fast = make_server(seeded, "127.0.0.1", 0)
    legacy = make_server(seeded, "127.0.0.1", 0, legacy_wire=True)
    try:
        assert fast.RequestHandlerClass.wbufsize == -1 and fast.RequestHandlerClass.nodelay
        assert legacy.RequestHandlerClass.wbufsize == 0 and not legacy.RequestHandlerClass.nodelay
    finally:
        fast.server_close()
        legacy.server_close()
