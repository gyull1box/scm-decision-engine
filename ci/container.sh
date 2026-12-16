#!/usr/bin/env bash
# Dedicated CI runner only. Never attach to the local stockpulse project.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${CI_RUN_ID:?unique run id required}"
[[ "$CI_RUN_ID" =~ ^[a-z0-9-]+$ ]] || exit 2
export COMPOSE_PROJECT_NAME="stockpulse-ci-$CI_RUN_ID"
export STOCKPULSE_IMAGE="stockpulse:ci-$CI_RUN_ID" SCM_DEMO=1
export UI_PORT=59501 API_PORT=59000 MLFLOW_PORT=56000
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
bash tests/compose_outage.sh
bash stockpulse.sh test
image_id=$(docker image inspect --format '{{.Id}}' "$STOCKPULSE_IMAGE")
for service in postgres api dashboard mlflow drift retrain; do
  container=$(bash stockpulse.sh ps -q "$service")
  [[ "$(docker inspect --format '{{.State.Health.Status}}' "$container")" == healthy ]]
  if [[ "$service" != postgres ]]; then
    [[ "$(docker inspect --format '{{.Image}}' "$container")" == "$image_id" ]]
  fi
done
echo "image_id=$image_id" | tee -a "${GITHUB_OUTPUT:-/dev/null}"
if [[ "${EXPORT_IMAGE:-false}" == true ]]; then
  docker save "$STOCKPULSE_IMAGE" | gzip -1 > stockpulse.tar.gz
fi
