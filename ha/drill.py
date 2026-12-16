"""Fail only the isolated edge guests and measure new HTTP connections through the VIP."""
import concurrent.futures
import http.client
import json
import socket
import time
from pathlib import Path

NODES = ("edge-11", "edge-12")
PATHS = {8000: "/health/ready", 8501: "/_stcore/health"}


def control(action, node):
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(10)
        channel.connect("/tmp/control.sock")
        channel.sendall(f"{action} {node}\n".encode())
        if channel.recv(64) != b"ok\n":
            raise RuntimeError("Command failed")


def probe(port, origin, direct=None):
    start = time.monotonic()
    row = {"port": port, "start": start - origin, "ok": False}
    conn = http.client.HTTPConnection("127.0.0.1", direct or port, timeout=1)
    try:
        conn.request("GET", PATHS[port])
        resp = conn.getresponse()
        body = resp.read()
        valid = json.loads(body)["status"] == "ready" if port == 8000 else body.strip() == b"ok"
        row.update(node=resp.getheader("X-HA-Node"), route=resp.getheader("X-SP-Route"),
                   status=resp.status)
        row["ok"] = resp.status == 200 and valid and row["node"] in NODES
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        row["error"] = type(exc).__name__
    finally:
        conn.close()
    row["end"] = time.monotonic() - origin
    return row


def ready():
    for _ in range(90):
        rows = [probe(8000, 0, port) for port in (9011, 9012, 8000)] + [probe(8501, 0)]
        if (all(r["ok"] for r in rows) and [r["node"] for r in rows[:2]] == list(NODES)
                and rows[2]["node"] == rows[3]["node"] and len({r["route"] for r in rows}) == 1):
            return rows[2]["node"]
        time.sleep(1)
    raise TimeoutError("Both edges and the VIP must be healthy")


def summarize(rows, active, fault):
    standby = next(n for n in NODES if n != active)
    result = {}
    for port in PATHS:
        samples = [r for r in rows if r["port"] == port]
        before = [r for r in samples if r["end"] < fault]
        after = [r for r in samples if r["start"] >= fault and r["ok"]]
        if not before or not all(r["ok"] and r["node"] == active for r in before):
            raise RuntimeError("Unstable baseline")
        if len(after) < 5 or not all(r["ok"] and r["node"] == standby for r in samples[-5:]):
            raise RuntimeError("No stable failover")
        first = min(r["end"] for r in after if r["node"] == standby)
        oks = sorted(r["end"] for r in samples if r["ok"])
        result[port] = dict(requests=len(samples), failures=sum(not r["ok"] for r in samples),
                            recovery_s=round(first - fault, 3),
                            max_success_gap_s=round(max(b-a for a, b in zip(oks, oks[1:])), 3))
    return result


def drill(action):
    active = ready()
    origin = time.monotonic()
    fault = None
    futures = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
            for i in range(60):
                time.sleep(max(0, origin + i * .2 - time.monotonic()))
                if i == 10:
                    fault = time.monotonic() - origin
                    control(action, active)
                for port in PATHS:
                    futures.append(pool.submit(probe, port, origin))
        rows = [f.result() for f in futures]
        evidence = dict(action=action, active=active, fault=fault, samples=rows)
        path = Path(f"/tmp/{action}.json")
        path.write_text(json.dumps(evidence))
        print(action, active, summarize(rows, active, fault), flush=True)
    finally:
        if fault is not None:
            control("boot" if action == "poweroff" else "start", active)
    if ready() == active:
        raise RuntimeError("Unexpected preemption")
    time.sleep(5)


if __name__ == "__main__":
    drill("stop")
    drill("poweroff")
    print("Recovered both edge guests. Active:", ready())
