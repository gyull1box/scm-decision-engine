"""Digest-pinned Compose deployment for a dedicated StockPulse demo host."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "ghcr.io/gyull1box/scm-decision-engine"
PROJECT = "stockpulse-release"
DIRECTORY = ROOT / ".local" / PROJECT
APPS = ("api", "dashboard", "mlflow", "drift", "retrain", "receiver")
INFRA = ("postgres", "grafana", "prometheus", "alertmanager")
PORTS = dict(API_PORT=51800, UI_PORT=51850, MLFLOW_PORT=51500,
             PROM_PORT=51990, ALERT_PORT=51993, GRAFANA_PORT=51300)


def digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ValueError("Expected sha256:<64 lowercase hex characters>")
    return value


def run(*args, capture=False, **kwargs):
    result = subprocess.run(args, cwd=ROOT, text=True, check=True,
                            stdout=subprocess.PIPE if capture else None, **kwargs)
    if capture:
        return result.stdout.strip()


def compose(ref, *args, capture=False):
    env = {**os.environ, **{k: str(v) for k, v in PORTS.items()}}
    for key in ("PULSE_DB_PASS", "PULSE_BUYER", "PULSE_PLANNER"):
        env.pop(key, None)
    env.update(STOCKPULSE_IMAGE=f"{REGISTRY}@{digest(ref)}", SCM_DEMO="1",
               STOCKPULSE_PULL_POLICY="always" if args[0] == "pull" else "never",
               POLL_SECONDS="900", COMPOSE_PROFILES="ops")
    return run("docker", "compose", "-p", PROJECT, "--env-file", str(DIRECTORY / "demo.env"),
               "-f", "docker-compose.yml", *args, env=env, capture=capture)


def image_id(ref):
    return digest(run("docker", "image", "inspect", "--format", "{{.Id}}",
                      f"{REGISTRY}@{digest(ref)}", capture=True))


def activate(ref):
    expected = image_id(ref)
    print(f"Activating {REGISTRY}@{ref} image={expected}", flush=True)
    compose(ref, "up", "-d", "--no-build", "--wait", "--wait-timeout", "600")
    for service in APPS + INFRA:
        container = compose(ref, "ps", "-q", service, capture=True)
        actual, health = run("docker", "inspect", "--format", "{{.Image}} {{.State.Health.Status}}",
                             container, capture=True).split()
        if health != "healthy" or (service in APPS and actual != expected):
            raise RuntimeError(f"{service} failed health or image identity check")
    compose(ref, "exec", "-T", "api", "python", "-m", "pytest", "-q",
            "-p", "no:cacheprovider", "tests/compose_smoke.py")
    print(f"Verified {ref} services=10 app_images=6", flush=True)


def save(path, state):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state) + "\n", encoding="utf-8")
    os.replace(temp, path)


def switch(path, target=None):
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    old = digest(state["current"]) if state else None
    if target is None:
        if not state.get("previous"):
            raise ValueError("No previous successful deployment")
        target = digest(state["previous"])
    else:
        target = digest(target)
        # Fetch once for every service sharing the same immutable application image.
        compose(target, "pull", "--policy", "always", "api")
    image_id(target)
    if old and target != old:
        image_id(old)  # retain a locally runnable fallback before replacing anything
    try:
        activate(target)
        if old != target:
            state = {"current": target, "previous": old}
            save(path, state)
    except (Exception, KeyboardInterrupt):
        if old and old != target:
            print(f"Switch failed. Restoring {old} from local cache", file=sys.stderr)
            activate(old)
        raise
    print(json.dumps(state), flush=True)
    return state


def main():
    import fcntl  # Linux / WSL
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("deploy").add_argument("digest", type=digest)
    for command in ("status", "rollback", "down"):
        commands.add_parser(command)
    args = parser.parse_args()
    os.umask(0o077)
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    path = DIRECTORY / "state.json"
    with (DIRECTORY / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        env = DIRECTORY / "demo.env"
        if not env.exists():
            if path.exists() or args.command != "deploy":
                raise ValueError("Missing release environment")
            with env.open("x") as file:
                for name in ("PULSE_DB_PASS", "PULSE_BUYER", "PULSE_PLANNER"):
                    print(f"{name}={secrets.token_hex(32)}", file=file)
        if args.command in ("deploy", "rollback"):
            switch(path, getattr(args, "digest", None))
        else:
            state = json.loads(path.read_text()) if path.exists() else {}
            print(json.dumps(state))
            compose(state.get("current", "sha256:" + "0"*64),
                    "ps" if args.command == "status" else "down")


if __name__ == "__main__":
    main()
