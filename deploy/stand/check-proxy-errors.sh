#!/bin/sh
# Use production Caddy rules on a private, disposable network. No stand ports or volumes.
set -eu
project_root=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd)
scratch=$(mktemp -d)
network="findocs-proxy-check-$$"
upstream="$network-upstream"
edge="$network-edge"

cleanup() {
    docker rm -f "$edge" "$upstream" >/dev/null 2>&1 || true
    docker network rm "$network" >/dev/null 2>&1 || true
    rm -rf "$scratch"
}
trap cleanup EXIT
docker network create --internal "$network" >/dev/null

cat > "$scratch/upstream.py" <<'PY'
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from uuid import uuid4


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        status, code = {
            "/api/check/503": (503, "service_unavailable"),
            "/api/check/504": (504, "llm_timeout"),
        }.get(self.path.split("?", 1)[0], (200, "ok"))
        request_id = str(uuid4())
        body = json.dumps({
            "error": {"code": code, "message": "Test upstream", "request_id": request_id}
        }).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-ID", request_id)
        if status == 503:
            self.send_header("Retry-After", "3")
        self.end_headers()
        self.wfile.write(body)


HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
PY

cat > "$scratch/client.py" <<'PY'
import json
import socket
import ssl
import sys
import time
from http.client import HTTPSConnection


class ProxyConnection(HTTPSConnection):
    def connect(self):
        raw = socket.create_connection(("edge", 443), timeout=self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


expected = {502: "proxy_error", 503: "service_unavailable", 504: "llm_timeout"}
context = ssl.create_default_context(cafile="/check/ca.pem")
for status in map(int, sys.argv[1:]):
    for attempt in range(10):
        connection = ProxyConnection("findocs.localhost", context=context, timeout=5)
        try:
            connection.request(
                "GET",
                f"/api/check/{status}?token=synthetic-query-marker",
                headers={"Authorization": "Bearer synthetic-header-marker"},
            )
            response = connection.getresponse()
            body = json.loads(response.read())
            if response.status == status:
                break
        except (OSError, ValueError):
            if attempt == 9:
                raise
        finally:
            connection.close()
        time.sleep(0.5)
    assert response.status == status, (status, response.status, body)
    assert response.getheader("Content-Type").startswith("application/json")
    assert response.getheader("Cache-Control") == "no-store"
    assert body["error"]["code"] == expected[status], body
    assert body["error"]["message"]
    assert body["error"]["request_id"] == response.getheader("X-Request-ID")
    if status == 503:
        assert response.getheader("Retry-After") == "3"
    print(f"PASS HTTPS {status}: {expected[status]}")
PY

docker run -d --name "$upstream" --network "$network" --network-alias api \
    -v "$scratch:/check:ro" python:3.12-slim python /check/upstream.py >/dev/null
docker run -d --name "$edge" --network "$network" --network-alias edge \
    -v "$project_root/deploy/stand/Caddyfile:/etc/caddy/Caddyfile:ro" \
    caddy:2.10.2-alpine >/dev/null

for i in 1 2 3 4 5 6 7 8 9 10; do
    if docker exec "$edge" cat /data/caddy/pki/authorities/local/root.crt > "$scratch/ca.pem"; then
        break
    fi
    sleep 1
done
test -s "$scratch/ca.pem"
client() {
    docker run --rm --network "$network" -v "$scratch:/check:ro" \
        python:3.12-slim python /check/client.py "$@"
}
client 503 504
docker stop "$upstream" >/dev/null
client 502

docker logs "$edge" > "$scratch/access.log" 2>&1
python3 - "$scratch/access.log" <<'PYCODE'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as file:
    entries = [json.loads(line) for line in file if line.startswith("{")]
checks = [event for event in entries if event.get("request_path", "").startswith("/api/check/")]
assert {event["status"] for event in checks} >= {502, 503, 504}, checks
for event in checks:
    assert "uri" not in event["request"] and "headers" not in event["request"]
    assert "resp_headers" not in event
    assert "synthetic-query-marker" not in json.dumps(event)
    assert "synthetic-header-marker" not in json.dumps(event)
print("PASS HTTPS access log: paths and statuses present, query and headers omitted")
PYCODE
