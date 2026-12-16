"""Mock services for the live "possible vs actual exposure" demo (proposal section 6).

One tiny stdlib HTTP server, configured by environment variables, plays every role:

  MOCK_NAME      service name used in logs
  MOCK_RECORDS   N  -> serve N synthetic records on GET /records (the "database"); 0 = none
  MOCK_UPSTREAMS comma-separated full URLs this service may call (its real runtime
                 dependencies), e.g. http://db:8080/records
  MOCK_ACTIVE    "true": GET /export calls every upstream and returns what it got (a real
                 multi-hop transfer); "false": the code path exists but is never taken
                 (a declared-but-unused dependency)
  PORT           listen port (default 8080)

Endpoints: GET /records, GET /public, GET /export, GET /stats (counters), GET /healthz.
Every record is clearly synthetic (``SYNTHETIC-PATIENT-0001``): no real data is ever involved.
Outbound calls and the number of records seen are counted, so the experiment can prove whether
sensitive records *actually* reached the public endpoint, independent of what the graph predicts.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NAME = os.environ.get("MOCK_NAME", "mock")
RECORDS = int(os.environ.get("MOCK_RECORDS", "0"))
UPSTREAMS = [u.strip().rstrip("/") for u in os.environ.get("MOCK_UPSTREAMS", "").split(",")
             if u.strip()]
ACTIVE = os.environ.get("MOCK_ACTIVE", "false").lower() == "true"
PORT = int(os.environ.get("PORT", "8080"))

_lock = threading.Lock()
STATS = {"name": NAME, "served_records": 0, "upstream_calls": 0, "records_received": 0,
         "public_requests": 0, "exports": 0}
PUBLIC_CATALOG = "PUBLIC-CATALOG-V1"  # static, independent of the patient records


def _records() -> list[dict]:
    return [{"id": f"SYNTHETIC-PATIENT-{i:04d}", "diagnosis": "synthetic", "source": NAME}
            for i in range(1, RECORDS + 1)]


def _fetch(url: str) -> tuple[list[dict], str | None]:
    with urllib.request.urlopen(url, timeout=3) as resp:  # noqa: S310 - cluster-internal http
        body = json.loads(resp.read())
    public = body.get("public_data")
    return list(body.get("records", [])), public if isinstance(public, str) else None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._send(200, {"status": "ok"})
        elif path == "/stats":
            with _lock:
                self._send(200, dict(STATS))
        elif path == "/records":
            recs = _records()
            with _lock:
                STATS["served_records"] += len(recs)
            self._send(200, {"records": recs})
        elif path == "/public":
            with _lock:
                STATS["public_requests"] += 1
            self._send(200, {"records": [], "public_data": PUBLIC_CATALOG})
        elif path == "/export":
            received: list[dict] = []
            public_data: list[str] = []
            if ACTIVE:
                for target in UPSTREAMS:  # real runtime dependencies
                    with _lock:
                        STATS["upstream_calls"] += 1
                    try:
                        recs, public = _fetch(target)
                        received += recs
                        if public is not None:
                            public_data.append(public)
                    except OSError as exc:
                        print(json.dumps({"event": "upstream_error", "target": target,
                                          "error": str(exc)}), flush=True)
            with _lock:
                STATS["exports"] += 1
                STATS["records_received"] += len(received)
            print(json.dumps({"event": "export", "name": NAME, "records": len(received)}),
                  flush=True)
            self._send(200, {"records": received, "public_data": public_data,
                             "served_by": NAME})
        else:
            self._send(404, {"error": "not found"})


def main() -> int:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)  # noqa: S104 - container bind
    print(json.dumps({"event": "mock-listening", "name": NAME, "port": PORT, "active": ACTIVE,
                      "upstreams": UPSTREAMS, "records": RECORDS}), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
