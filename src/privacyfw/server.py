"""HTTPS webhook server (stdlib only).

POST /validate  AdmissionReview v1 -> AdmissionReview v1
GET  /healthz   liveness
GET  /readyz    readiness (503 while draining before a shutdown)
GET  /stats     decision counters and recent latency percentiles

TLS handshakes happen in the per-connection worker thread, not in the accept loop, so a slow
or hostile client cannot stall other requests. Request bodies are size-limited and sockets
have timeouts ("bounded timeouts", proposal section 4).
"""

from __future__ import annotations

import json
import logging
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlsplit

log = logging.getLogger("privacyfw.server")

MAX_BODY_BYTES = 4 * 1024 * 1024
SOCKET_TIMEOUT_S = 10


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "privacyfw"
    timeout = SOCKET_TIMEOUT_S
    # Headers and body must leave in ONE segment: with the default unbuffered wfile they were two
    # small writes, and Nagle + the API server's delayed ACK added a flat ~45 ms to every admission
    # (found by the live RQ2 run: an allow-everything webhook already cost ~50 ms p95).
    wbufsize = -1
    nodelay = True
    controller: Any = None  # injected per-server via subclass
    bench_endpoints: bool = False  # opt-in: serves /allow, the RQ2 "allow-only" condition

    def setup(self) -> None:
        if self.nodelay:
            try:
                self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass  # not a TCP socket (never in production); correctness is unaffected
        if isinstance(self.request, ssl.SSLSocket):
            self.request.settimeout(self.timeout)
            self.request.do_handshake()
        super().setup()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass  # decisions are logged by the controller; keep stderr quiet

    @property
    def draining(self) -> bool:
        event = getattr(self.server, "draining", None)
        return bool(event is not None and event.is_set())

    def _send(self, code: int, payload: Any, close: bool = False) -> None:
        close = close or self.draining  # tell keep-alive clients to reconnect elsewhere
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    @property
    def route(self) -> str:
        """Request path without the query string.

        The real kube-apiserver calls ``POST /validate?timeout=5s``; matching on the raw
        ``self.path`` made every live admission request a 404 (found on the first Kind run).
        """
        return urlsplit(self.path).path

    def do_GET(self) -> None:  # noqa: N802
        if self.route == "/readyz" and self.draining:
            self._send(503, {"status": "draining"})
        elif self.route in ("/healthz", "/readyz"):
            self._send(200, {"status": "ok"})
        elif self.route == "/stats":
            self._send(200, self.controller.stats.snapshot())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.route == "/allow" and self.bench_endpoints:
            self._allow_only()
            return
        if self.route != "/validate":
            self._send(404, {"error": "not found"}, close=True)
            return
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            self._send(415, {"error": "Content-Type must be application/json"}, close=True)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send(411, {"error": "Content-Length required"}, close=True)
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._send(413, {"error": f"body exceeds {MAX_BODY_BYTES} bytes"}, close=True)
            return
        raw = self.rfile.read(length)
        try:
            review = json.loads(raw)
            response = self.controller.review(review)
        except ValueError as exc:  # bad JSON or not an AdmissionReview
            self._send(400, {"error": str(exc)})
            return
        self._send(200, response)


    def _allow_only(self) -> None:
        """Benchmark floor (proposal RQ2 'allow-only webhook'): parse the AdmissionReview and
        allow it without reading cluster state or analysing anything."""
        try:
            length = int(self.headers.get("Content-Length", ""))
            review = json.loads(self.rfile.read(length))
            uid = review["request"].get("uid", "")
        except (ValueError, KeyError, TypeError, AttributeError):
            self._send(400, {"error": "not an AdmissionReview"}, close=True)
            return
        self._send(200, {"apiVersion": "admission.k8s.io/v1", "kind": "AdmissionReview",
                         "response": {"uid": uid, "allowed": True}})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    ssl_context: Optional[ssl.SSLContext] = None
    draining: threading.Event

    def get_request(self) -> tuple[Any, Any]:
        sock, addr = super().get_request()
        if self.ssl_context is not None:
            sock = self.ssl_context.wrap_socket(
                sock, server_side=True, do_handshake_on_connect=False
            )
        return sock, addr

    def handle_error(self, request: Any, client_address: Any) -> None:
        log.warning("connection error from %s", client_address, exc_info=False)


def make_server(
    controller: Any,
    host: str = "127.0.0.1",
    port: int = 0,
    certfile: Optional[str] = None,
    keyfile: Optional[str] = None,
    bench_endpoints: bool = False,
    legacy_wire: bool = False,
) -> ThreadingHTTPServer:
    """Build (but do not start) the webhook server. ``port=0`` picks a free port.

    ``legacy_wire=True`` restores the original unbuffered writes without TCP_NODELAY. It exists
    only so the live benchmark can measure the cost of that bug (ablation); never use it."""
    attrs: dict[str, Any] = {"controller": controller, "bench_endpoints": bench_endpoints}
    if legacy_wire:
        attrs.update({"wbufsize": 0, "nodelay": False})
    handler = type("Handler", (_Handler,), attrs)
    server = _Server((host, port), handler)
    server.draining = threading.Event()
    if certfile:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        server.ssl_context = ctx
    return server
