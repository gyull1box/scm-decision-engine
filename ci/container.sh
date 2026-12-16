#!/usr/bin/env bash
# Dedicated CI runner only. Never attach to the local stockpulse project.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${CI_RUN_ID:?unique run id required}"
[[ "$CI_RUN_ID" =~ ^[a-z0-9-]+$ ]] || exit 2
export COMPOSE_PROJECT_NAME="stockpulse-ci-$CI_RUN_ID"
export STOCKPULSE_IMAGE="stockpulse:ci-$CI_RUN_ID" SCM_DEMO=1
export UI_PORT=59501 API_PORT=59000 MLFLOW_PORT=56000
export COMPOSE_PROFILES=ops POLL_SECONDS=900
if [[ -n "$(docker volume ls -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME")" ]]; then
  echo 'A previous project already owns these volumes' >&2
  exit 2
fi
cleanup() {
  local status=$?
  if ((status != 0)); then
    bash stockpulse.sh ps -a || true
    bash stockpulse.sh logs --tail 40 init seed drift retrain || true
  fi
  bash stockpulse.sh down -v --remove-orphans
}
trap cleanup EXIT
bash stockpulse.sh
bash stockpulse.sh exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
bash stockpulse.sh exec -T alertmanager amtool check-config /etc/alertmanager/alertmanager.yml
if [[ "${CHECK_WORKSHOP:-0}" == 1 ]]; then
  decision_counts() {
    bash stockpulse.sh exec -T postgres psql -U pulse -Atc \
      "SELECT (SELECT count(*) FROM ops.feedback), (SELECT count(*) FROM ops.outbox),
              (SELECT count(*) FROM ops.proposal_history WHERE state='PENDING')"
  }
  before=$(decision_counts)
  python ci/workshop.py
  after=$(decision_counts)
  echo "Practice feedback|outbox|pending: $before -> $after"
  [[ "$before" == "0|0|4" && "$before" == "$after" ]]
fi
if [[ "${CHECK_GRAFANA:-0}" == 1 ]]; then python ci/grafana.py baseline; fi
bash tests/monitor_outage.sh
if [[ "${CHECK_GRAFANA:-0}" == 1 ]]; then python ci/grafana.py recovered; fi
bash tests/compose_outage.sh
bash stockpulse.sh test
image_id=$(docker image inspect --format '{{.Id}}' "$STOCKPULSE_IMAGE")
# Readiness may recover before Docker's next scheduled health probe.
deadline=$((SECONDS + 90))
for service in postgres api dashboard mlflow drift retrain receiver prometheus alertmanager grafana; do
  container=$(bash stockpulse.sh ps -q "$service")
  while true; do
    health=$(docker inspect --format '{{.State.Health.Status}}' "$container")
    echo "$service health=$health"
    [[ "$health" == healthy ]] && break
    (( SECONDS < deadline )) || exit 1
    sleep 2
  done
  if [[ "$service" =~ ^(api|dashboard|mlflow|drift|retrain|receiver)$ ]]; then
    actual=$(docker inspect --format '{{.Image}}' "$container")
    echo "$service image=$actual expected=$image_id"
    [[ "$actual" == "$image_id" ]]
  fi
done
echo "image_id=$image_id" | tee -a "${GITHUB_OUTPUT:-/dev/null}"
if [[ "${EXPORT_IMAGE:-false}" == true ]]; then
  docker save "$STOCKPULSE_IMAGE" | gzip -1 > stockpulse.tar.gz
fi
