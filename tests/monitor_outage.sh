#!/usr/bin/env bash
# Only for the isolated demo described in docs/observability.md.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "${COMPOSE_PROJECT_NAME:-}" == pulseops || "${COMPOSE_PROJECT_NAME:-}" =~ ^stockpulse-ci-[0-9]+-[0-9]+$ ]] || exit 2
compose=(docker compose -p "$COMPOSE_PROJECT_NAME" --profile ops --env-file .local/stockpulse.env -f docker-compose.yml)
start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
ready() {
  "${compose[@]}" exec -T api python -c 'import httpx;print(httpx.get("http://127.0.0.1:8000/health/ready",timeout=6).status_code)'
}
delivered() {
  "${compose[@]}" logs --since "$start" receiver | grep -F "\"status\": \"$1\", \"name\": \"$2\", \"job\": \"$3\""
}
wait_alert() {
  for i in {1..60}; do
    if delivered "$1" "$2" "$3"; then return 0; fi
    sleep 3
  done
  echo "Missing $1 $2" >&2
  return 1
}
restore_services() {
  # Compose checks the API dependency immediately when starting drift.
  # Wait for the next Docker probe after PostgreSQL accepts requests again.
  "${compose[@]}" start postgres || return 1
  local api_id deadline
  api_id=$("${compose[@]}" ps -q api) || return 1
  deadline=$((SECONDS + 90))
  while (( SECONDS < deadline )); do
    if [[ "$(docker inspect -f '{{.State.Health.Status}}' "$api_id")" == healthy ]] &&
       [[ "$(ready)" == 200 ]]; then
      "${compose[@]}" start drift
      return
    fi
    sleep 2
  done
  echo "API did not recover after PostgreSQL restart" >&2
  return 1
}
[[ "$(ready)" == 200 ]]
trap restore_services EXIT
"${compose[@]}" stop drift postgres
[[ "$(ready)" == 503 ]]
echo "readiness 503"
wait_alert firing DatabaseUnavailable api
wait_alert firing TargetDown drift
if [[ "${CHECK_GRAFANA:-0}" == 1 ]]; then python ci/grafana.py outage; fi
trap - EXIT
restore_services
wait_alert resolved DatabaseUnavailable api
wait_alert resolved TargetDown drift
[[ "$(ready)" == 200 ]]
echo "readiness 200"
