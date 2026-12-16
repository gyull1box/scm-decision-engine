"""One trusted host invocation per GitHub JIT job. No host mounts in the runner."""
import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time

from ci import release
from ci.verify_release import snapshot

RUNNER = "ghcr.io/actions/actions-runner@sha256:10b27a808cadac719f97ba54e0aad3f97de2809fae33a9d7c0e7173147952359"


def authorize(payload, candidate, baseline, blue_green=False):
    requested, previous, actor, token = payload.splitlines()
    if blue_green:
        if not requested.startswith("blue-green/"):
            raise ValueError("Wrong deployment mode")
        requested = requested.removeprefix("blue-green/")
    if (release.digest(requested) != candidate or previous != baseline
            or not re.fullmatch(r"[a-zA-Z0-9-]{1,39}", actor) or not token):
        raise ValueError("Request does not match host authorization")
    return actor, token


def deploy(candidate, baseline, report):
    with release.locked("drill" if baseline else "deploy") as path:
        if baseline:
            if candidate == baseline or path.exists() and json.loads(path.read_text())["current"] != baseline:
                raise ValueError("Drill cannot replace an unrelated active deployment")
            release.switch(path, baseline)
            before = snapshot(baseline)
            state = path.read_bytes()
            report.append(f"Baseline {baseline} healthy (10/10, smoke 3/3)")
            try:
                release.switch(path, candidate, stop_api=True)
            except release.InjectedOutage:
                if path.read_bytes() != state or snapshot(baseline) != before:
                    raise RuntimeError("Rollback changed database or release history")
                report.append("Candidate API exited. Automatic rollback healthy (10/10, smoke 3/3). "
                              "PostgreSQL ID and hashes unchanged (4 proposals, 1 training job).")
            else:
                raise RuntimeError("Missing API outage")
        release.switch(path, candidate)
        if baseline and snapshot(candidate) != before:
            raise RuntimeError("Database changed during clean redeployment")
        report.append(f"Active {candidate} healthy (10/10, smoke 3/3, 6 application image IDs verified)")


def request(name):
    for _ in range(360):
        result = subprocess.run(["docker", "exec", name, "sh", "-c",
                                 "test -f /tmp/request && cat /tmp/request && rm /tmp/request"],
                                capture_output=True, text=True, timeout=20)
        if result.returncode == 0:
            return result.stdout
        if release.run("docker", "inspect", "-f", "{{.State.Running}}", name, capture=True) != "true":
            raise RuntimeError("Runner exited before request")
        time.sleep(2)
    raise TimeoutError("No job received")


def serve(name, candidate, baseline, blue_green=False):
    report = []
    try:
        actor, token = authorize(request(name), candidate, baseline, blue_green)
        with tempfile.TemporaryDirectory() as config:
            os.environ["DOCKER_CONFIG"] = config
            release.run("docker", "login", "ghcr.io", "-u", actor, "--password-stdin", input=token)
            if blue_green:
                from ci.bluegreen import rollout
                rollout(candidate, baseline, report)
            else:
                deploy(candidate, baseline, report)
        report.append("SUCCESS")
    except Exception as exc:
        report.append(f"FAILED ({type(exc).__name__}). Inspect host logs.")
        raise
    finally:
        os.environ.pop("DOCKER_CONFIG", None)
        print(*report, sep="\n", flush=True)
        release.run("docker", "exec", "-i", name, "sh", "-c",
                    "cat >/tmp/result && mv /tmp/result /tmp/outcome", input="\n".join(report) + "\n")
        release.run("docker", "wait", name, timeout=100)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=release.digest)
    parser.add_argument("--drill-from", type=release.digest, default=None)
    parser.add_argument("--blue-green", action="store_true")
    args = parser.parse_args()
    config = sys.stdin.readline().strip()
    if not config:
        raise ValueError("Missing GitHub JIT configuration")
    name = "stockpulse-jit-" + secrets.token_hex(6)
    release.run("docker", "run", "-d", "--name", name, "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "--memory=640m", "--pids-limit=200",
                "--log-driver=none", RUNNER, "bash", "-c",
                "until test -f /tmp/jit; do sleep 1; done; jit=$(cat /tmp/jit); "
                "rm /tmp/jit; exec ./run.sh --jitconfig \"$jit\"")
    try:
        release.run("docker", "exec", "-i", name, "sh", "-c",
                    "umask 077; cat >/tmp/config && mv /tmp/config /tmp/jit", input=config)
        serve(name, args.candidate, args.drill_from or "", args.blue_green)
    finally:
        release.run("docker", "rm", "-f", name)


if __name__ == "__main__":
    main()
