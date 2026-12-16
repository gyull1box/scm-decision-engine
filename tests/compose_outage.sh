#!/usr/bin/env bash
# Opt-in only. Interrupts the dedicated local demo database briefly.
set -euo pipefail
cd "$(dirname "$0")/.."
compose=(docker compose --env-file .local/stockpulse.env -f docker-compose.yml)
probe() {
  curl --max-time 8 -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${API_PORT:-58000}/health/ready"
}
counts() {
  "${compose[@]}" exec -T postgres psql -U pulse -Atc \
    'SELECT (SELECT count(*) FROM ops.proposal),(SELECT count(*) FROM ops.retrain_job)'
}
before=$(counts)
[[ "$(probe)" == 200 ]]
echo "ready 200, proposals|jobs $before"
trap '"${compose[@]}" start postgres' EXIT
"${compose[@]}" stop postgres
offline=$(probe)
echo "offline $offline"
[[ "$offline" == 503 ]]
"${compose[@]}" start postgres
trap - EXIT
for i in {1..30}; do
  if [[ "$(probe)" == 200 ]]; then
    after=$(counts)
    echo "recovered 200, proposals|jobs $after"
    [[ "$after" == "$before" ]]
    exit 0
  fi
  sleep 1
done
exit 1
