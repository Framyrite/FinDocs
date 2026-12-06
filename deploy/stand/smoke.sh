#!/bin/sh
set -eu

compose() { docker compose -f compose.stand.yml "$@"; }
origin="https://findocs.localhost:${STAND_PORT:-8443}"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
compose exec -T caddy cat /data/caddy/pki/authorities/local/root.crt > "$scratch/ca.pem"

fetch() {
    curl -fsS --max-time 130 --retry 5 --retry-delay 1 --retry-connrefused --cacert "$scratch/ca.pem" \
        --resolve "findocs.localhost:${STAND_PORT:-8443}:127.0.0.1" "$@"
}
fetch -D "$scratch/headers" "$origin/api/health" > "$scratch/health"
fetch "$origin/api/ready" > "$scratch/ready"
fetch "$origin/" > "$scratch/index"
fetch "$origin/invite" > "$scratch/spa"
cmp "$scratch/index" "$scratch/spa"
grep -qi '^strict-transport-security:' "$scratch/headers"
grep -qi '^content-security-policy:' "$scratch/headers"
grep -qi '^cache-control: no-store' "$scratch/headers"
for path in /health /ready /chat/ask /docs /api/docs; do
    code=$(fetch -o /dev/null -w '%{http_code}' "$origin$path" 2>/dev/null || true)
    [ "$code" = 404 ] || { echo "Expected 404 for $path, got $code" >&2; exit 1; }
done
python3 - "$scratch/ready" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as file:
    result = json.load(file)
if result.get("status") != "ok":
    raise SystemExit(f"Stand is not fully ready: {result}")
print(result)
PY
compose exec -T ollama ollama list
printf '%s\n' 'HTTPS, SPA deep link, API readiness, headers and legacy isolation passed.'
