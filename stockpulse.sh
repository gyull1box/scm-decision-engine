#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
mkdir -p .local
envfile=.local/stockpulse.env
if [[ ! -e "$envfile" ]]; then
  (set -C
   for name in PULSE_DB_PASS PULSE_BUYER PULSE_PLANNER; do
     printf '%s=%s\n' "$name" "$(openssl rand -hex 32)"
   done > "$envfile")
fi
compose=(docker compose --env-file "$envfile" -f docker-compose.yml)
if [[ "${1:-}" == monitor ]]; then
  export COMPOSE_PROFILES=ops
  shift
fi
case "${1:-up}" in
  up)
    labels=()
    if [[ -n "${GITHUB_SHA:-}" ]]; then
      labels+=(--label "org.opencontainers.image.revision=$GITHUB_SHA"
               --label "org.opencontainers.image.source=https://github.com/gyull1box/scm-decision-engine")
    fi
    # Restrict the build context before crossing the Windows/WSL filesystem boundary.
    tar -cf - Dockerfile .dockerignore requirements-*.txt src sql dashboard .streamlit ci \
      docs/replenishment-results.json tests | docker build "${labels[@]}" -t "${STOCKPULSE_IMAGE:-stockpulse:local}" -
    "${compose[@]}" up --no-build -d --wait --wait-timeout 600
    if [[ "${SCM_DEMO:-1}" == 1 ]]; then
      "${compose[@]}" exec -T api python -m pytest -q -p no:cacheprovider tests/compose_smoke.py
    fi
    "${compose[@]}" ps
    if [[ "${COMPOSE_PROFILES:-}" == ops ]]; then
      printf 'Grafana http://127.0.0.1:%s/d/scm/stockpulse\nPrometheus http://127.0.0.1:%s\nAlertmanager http://127.0.0.1:%s\n' "${GRAFANA_PORT:-53000}" "${PROM_PORT:-53990}" "${ALERT_PORT:-53993}"
    fi
    printf 'Dashboard http://127.0.0.1:%s\nAPI http://127.0.0.1:%s/docs\nMLflow http://127.0.0.1:%s\n' "${UI_PORT:-58501}" "${API_PORT:-58000}" "${MLFLOW_PORT:-55000}"
    ;;
  test) "${compose[@]}" exec -T api python -m pytest -q -p no:cacheprovider tests/compose_smoke.py ;;
  *) "${compose[@]}" "$@" ;;
esac
