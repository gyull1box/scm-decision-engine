#!/usr/bin/env bash
# Run on the trusted Linux Docker host. Keep the JIT config off argv and disk.
set -euo pipefail
cd "$(dirname "$0")/.."
repo=gyull1box/scm-decision-engine
mode=()
if [[ "${1:-}" == --blue-green ]]; then
  mode=(--blue-green)
  shift
fi
if [[ $# -lt 1 || $# -gt 2 || ! "$1" =~ ^sha256:[a-f0-9]{64}$ ]]; then
  echo "Usage: bash ci/start-runner.sh [--blue-green] CANDIDATE [DRILL_BASELINE]" >&2
  exit 2
fi
args=("$1")
if [[ $# == 2 ]]; then
  [[ "$2" =~ ^sha256:[a-f0-9]{64}$ && "$2" != "$1" ]] || exit 2
  args+=(--drill-from "$2")
fi
docker info >/dev/null
docker compose version
runner=$(python3 -c 'from ci.onprem import RUNNER; print(RUNNER)')
docker image inspect "$runner" >/dev/null 2>&1 || docker pull "$runner"
name=stockpulse-$(python3 -c 'import secrets; print(secrets.token_hex(6))')
echo "Waiting for one deployment job on $name"
gh api -X POST "repos/$repo/actions/runners/generate-jitconfig" \
  -f "name=$name" -F runner_group_id=1 -f 'labels[]=self-hosted' \
  -f 'labels[]=stockpulse-onprem' -f work_folder=_work --jq .encoded_jit_config |
  python3 -u -m ci.onprem "${mode[@]}" "${args[@]}"
