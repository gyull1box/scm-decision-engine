"""One-shot drill on the dedicated stockpulse-dbha synthetic database."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess

DC = ["bash", "dbha/compose.sh"]
PROBE = DC + ["exec", "-T", "probe", "python3", "-u", "/probe.py"]
NODES = ("pg1", "pg2", "pg3")


def checked(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=240).strip()


def run(*args):
    subprocess.run(DC + list(args), check=True, timeout=360)


def probe(action):
    return json.loads(checked(*PROBE, action))


def validate(rows, fault, keys):
    expected = {r["key"]: hashlib.md5(r["key"].encode()).hexdigest()
                for r in rows if r["channel"] == "write" and r["ok"]}
    sent = {r["key"] for r in rows if r["channel"] == "write"}
    if (not expected or not set(keys) <= sent or any(keys.get(k) != v for k, v in expected.items())
            or any(v != hashlib.md5(k.encode()).hexdigest() for k, v in keys.items())):
        raise RuntimeError("Missing, unexpected or corrupt journal entries")
    stats = {}
    for channel in ("write", "vip"):
        data = [r for r in rows if r["channel"] == channel]
        ok = sorted(r["end"] for r in data if r["ok"])
        after = [r["end"] for r in data if r["start"] >= fault and r["ok"]]
        if not any(t < fault for t in ok) or len(after) < 5 or not all(r["ok"] for r in data[-5:]):
            raise RuntimeError("Missing healthy baseline or recovery")
        stats[channel] = dict(attempts=len(data), failures=len(data)-len(ok),
                              recovery_s=round(min(after)-fault, 3),
                              max_gap_s=round(max(b-a for a, b in zip(ok, ok[1:])), 3))
    return dict(stats=stats, acknowledged=len(expected), lost=0, unknown_committed=len(keys)-len(expected))


def drill():
    state = probe("cluster")
    old = state["primary"]
    if old not in NODES:
        raise ValueError("Unexpected primary")
    cid = checked(*DC, "ps", "-q", old)
    labels = json.loads(checked("docker", "inspect", "-f", "{{json .Config.Labels}}", cid))
    if (labels["com.docker.compose.project"], labels["com.docker.compose.service"]) != ("stockpulse-dbha", old):
        raise ValueError("Not an isolated drill member")
    print("Before", state, flush=True)
    with subprocess.Popen(PROBE + ["traffic"], stdout=subprocess.PIPE, text=True) as stream:
        if stream.stdout.readline().strip() != "INJECT":
            raise RuntimeError("Traffic generator did not start")
        try:
            checked("docker", "kill", "--signal=KILL", cid)
            stamp = checked("docker", "inspect", "-f", "{{.State.FinishedAt}}", cid)
            fault = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
            output, _ = stream.communicate(timeout=90)
            if stream.returncode:
                raise RuntimeError("Traffic generator failed")
            rows = json.loads(output)
            evidence = probe("verify")
            summary = validate(rows, fault, evidence["keys"])
        finally:
            run("start", old)
    after = probe("rejoin")
    if after["primary"] != next(n for n, s in state["replicas"].items() if s == "sync"):
        raise RuntimeError("Expected the synchronous standby to take over")
    summary.update(before=state, after=after, hashes=evidence["hashes"])
    path = Path(".local/dbha-evidence")
    path.mkdir(parents=True, exist_ok=True)
    for row in rows:
        for k in ("start", "end"):
            row[k] = round(row[k] - fault, 6)
        row.pop("server", None)
    (path / "traffic.json").write_text(json.dumps(rows, indent=2))
    (path / "result.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


def main():
    run("build", "pg1", "lab")
    run("up", "-d", "--no-build", *NODES, "writer", "probe")
    print(probe("init"))
    run("run", "--rm", "--no-deps", "blue-api", "python", "-m", "src.runtime", "init")
    run("up", "-d", "--no-build", "--wait", "--wait-timeout", "150",
        "blue-api", "green-api", "blue-ui", "green-ui")
    run("up", "-d", "--no-build", "--wait", "--wait-timeout", "240", "bg-edge", "lab")
    print("Before hashes", probe("seed"))
    drill()


if __name__ == "__main__":
    main()
