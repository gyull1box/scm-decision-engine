#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export DBHA_DIR="${DBHA_DIR:-$PWD/.local/dbha}"
export HA_CONF="$DBHA_DIR/routes" BG_CONFIG="$DBHA_DIR/routes"
export BLUE_IMAGE="ghcr.io/gyull1box/scm-decision-engine@sha256:4c612ce240a1888ae7b6fb63a53ef69b1b619466dbe81020dc2740ec88165ed0"
export GREEN_IMAGE="ghcr.io/gyull1box/scm-decision-engine@sha256:b8bd97cfe4fd2214e8be819614011c8cc34c54e7b72dfe32663cf026d9da6190"
if [[ ! -f "$DBHA_DIR/demo.env" ]]; then
  umask 077
  mkdir -p "$HA_CONF"
  python3 - <<'PY'
import os, secrets
from pathlib import Path
from ci.bluegreen import config
root = Path(os.environ["DBHA_DIR"])
with (root / "demo.env").open("x") as f:
    for k in ("DBHA_ADMIN", "DBHA_REPL", "DBHA_REST", "PULSE_PLANNER", "PULSE_BUYER", "PULSE_DB_PASS"):
        print(k + "=" + secrets.token_hex(32), file=f)
routes = root / "routes"
routes.chmod(0o755)
file = routes / "default.conf"
file.write_text(config("green","blue"))
file.chmod(0o644)
PY
fi
exec docker compose -p stockpulse-dbha --env-file "$DBHA_DIR/demo.env" \
  -f ci/bluegreen.yml -f ha/compose.yml -f dbha/compose.yml "$@"
