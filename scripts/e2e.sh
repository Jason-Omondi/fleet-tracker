#!/usr/bin/env bash
# End-to-end check against fleet-stream checked out next to this repo, with its Docker stack running: start
# its ingest API and consumer, drive the virtual tracker over HTTP, stop ingest so uploads fail and are
# retried, then verify every acknowledged ping is stored exactly once. Used by CI.
# Usage: (cd ../fleet-stream && docker compose up -d --wait) && scripts/e2e.sh
set -euo pipefail
cd "$(dirname "$0")/.."
tracker=$PWD
python=${PYTHON:-python3}
out=$tracker/tmp/e2e
rm -rf "$out"; mkdir -p "$out"
cd "${FLEET_STREAM:-../fleet-stream}"
set -a; . ./.env; set +a
ext=$(go env GOEXE)
for svc in ingest consumer; do go build -o "bin/$svc$ext" "./cmd/$svc"; done

pids=()
start() { "./bin/$1$ext" >>"$out/$1.log" 2>&1 & pids+=($!); }
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT
fail() { echo "$1" >&2; exit 1; }
wait_for() {
  for _ in $(seq 60); do curl -fsS -o /dev/null "$1" && return; sleep 1; done
  fail "timed out waiting for $1"
}
uplink() { curl -fsS http://127.0.0.1:8765/api/state | "$python" -c 'import json, sys; print(json.load(sys.stdin)["uplink"][sys.argv[1]])' "$1"; }
lag() { docker compose exec -T redpanda rpk group describe fleet-consumer | awk '/TOTAL-LAG/ {print $2}'; }

start ingest; ingest=$!; start consumer
wait_for http://127.0.0.1:8080/readyz
wait_for http://127.0.0.1:9101/healthz

"$python" "$tracker/device/server.py" --vehicle-id e2e-tracker --autostart \
  --ingest-url http://127.0.0.1:8080/pings --ack-log "$out/acks.txt" >"$out/tracker.log" 2>&1 &
pids+=($!)
wait_for http://127.0.0.1:8765/api/state

sleep 45   # boot, eSIM download, attach and GNSS fix take about 25 s; then a batch every 15 s
[ "$(uplink acked)" -gt 0 ] || fail "no batch was acknowledged"
kill "$ingest"; wait "$ingest" || true
echo "stopped ingest: uploads fail and are retried"
sleep 30
backlog=$(uplink buffered); before=$(uplink acked)
start ingest
wait_for http://127.0.0.1:8080/readyz
sleep 40
failed=$(uplink failed); rejected=$(uplink rejected); delivered=$(($(uplink acked) - before))
echo "tracker: backlog=$backlog failed uploads=$failed delivered after restart=$delivered refused=$rejected"
[ "$failed" -gt 0 ] && [ "$backlog" -gt 0 ] && [ "$delivered" -ge "$backlog" ] && [ "$rejected" = 0 ] ||
  fail "the tracker didn't deliver its backlog after ingest came back"

for _ in $(seq 60); do [ "$(lag)" = "0" ] && break; sleep 2; done
[ "$(lag)" = "0" ] || fail "consumer lag did not reach 0"
docker compose cp "$out/acks.txt" timescaledb:/tmp/acks.txt
docker compose exec -T timescaledb psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -X -q <scripts/verify.sql
