"""Measure primary failure against a synthetic StockPulse database."""
import concurrent.futures
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sys
import time
from urllib.request import Request, urlopen
import uuid

import psycopg2

NODES = ("pg1", "pg2", "pg3")


def query(sql, params=(), host="writer", admin=False):
    with closing(psycopg2.connect(host=host, connect_timeout=2, dbname="postgres" if admin else "pulse",
                                  user="postgres" if admin else "pulse", options="-c statement_timeout=3000",
                                  password=os.environ["DBHA_ADMIN" if admin else "PULSE_DB_PASS"])) as db:
        db.autocommit = True
        with db.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []


def cluster():
    addresses = {socket.gethostbyname(n): n for n in NODES}
    primary = addresses[query("SELECT host(inet_server_addr())", admin=True)[0][0]]
    rows = query("SELECT application_name, sync_state FROM pg_stat_replication WHERE state='streaming'",
                 admin=True)
    followers = dict(rows)
    if (set(followers) != set(NODES) - {primary} or "sync" not in followers.values()
            or query("SHOW synchronous_commit", admin=True)[0][0] != "on"):
        raise RuntimeError("Not fully replicated")
    return dict(primary=primary, replicas=followers)


def wait_cluster():
    for _ in range(120):
        try:
            return cluster()
        except (RuntimeError, psycopg2.Error, OSError, KeyError):
            time.sleep(1)
    raise TimeoutError("No primary with two streaming followers and one synchronous standby")


def api(path, body=None, key=None, planner=False):
    token = os.environ["PULSE_PLANNER" if planner else "PULSE_BUYER"]
    headers = {"Authorization": "Bearer " + token}
    if key:
        headers.update({"Content-Type": "application/json", "Idempotency-Key": key, "If-Match": '"1"'})
    data = json.dumps(body).encode() if body else None
    with urlopen(Request("http://lab:8000" + path, data, headers), timeout=3) as response:
        if response.headers.get("X-HA-Node") not in ("edge-11", "edge-12"):
            raise RuntimeError("Not a VIP response")
        return json.load(response)


def snapshot(host="writer"):
    data = {}
    for table in ("proposal", "feedback", "outbox"):
        count, digest = query(f"SELECT count(*), md5(string_agg(to_jsonb(t)::text, ',' "
                              f"ORDER BY to_jsonb(t)::text)) FROM ops.{table} t", host=host)[0]
        if count != 1:
            raise RuntimeError("Expected one row per business table")
        data[table] = digest
    return data


def decision(plan):
    return api("/proposals/1/decision", {"action": "APPROVE", "reason": "HA drill"}, plan["key"])


def seed():
    query(Path("/fixture.sql").read_text())
    plan = dict(key=str(uuid.uuid4()))
    p = api("/proposals", {"run_id": 1, "model_uri": "demo-cqr"}, str(uuid.uuid4()), True)
    if p["id"] != 1 or decision(plan)["action"] != "APPROVE":
        raise RuntimeError("Missing approval")
    plan["hashes"] = snapshot()
    Path("/tmp/plan.json").write_text(json.dumps(plan))
    return plan["hashes"]


def attempt(channel, key):
    start = time.time()
    row = dict(channel=channel, start=start, key=key, ok=False)
    try:
        if channel == "write":
            row["server"] = query("INSERT INTO ops.ha_journal VALUES (%s,md5(%s)) "
                                  "RETURNING host(inet_server_addr())", (key, key))[0][0]
        elif api("/proposals/1")["action"] != "APPROVE":
            raise RuntimeError("Approval missing")
        row["ok"] = True
    except (OSError, psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
        row["error"] = getattr(exc, "code", None) or type(exc).__name__
    row["end"] = time.time()
    return row


def traffic():
    start = time.monotonic()
    jobs = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
        for i in range(160):
            time.sleep(max(0, start + i * .25 - time.monotonic()))
            for channel in ("write", "vip"):
                jobs.append(pool.submit(attempt, channel, str(uuid.uuid4())))
            if i == 12:
                print("INJECT", flush=True)
    return [job.result() for job in jobs]


def verify():
    plan = json.loads(Path("/tmp/plan.json").read_text())
    if snapshot() != plan["hashes"] or decision(plan)["action"] != "APPROVE" or snapshot() != plan["hashes"]:
        raise RuntimeError("Business rows changed on failover or replay")
    return dict(hashes=plan["hashes"], keys=journal("writer"))


def journal(node):
    return dict(query("SELECT id::text, payload FROM ops.ha_journal", host=node))


def rejoin():
    state = wait_cluster()
    for _ in range(40):
        if all(journal(node) == journal("writer") and snapshot(node) == snapshot() for node in NODES):
            return state
        time.sleep(1)
    raise RuntimeError("Replica contents differ")


def init():
    state = wait_cluster()
    query("CREATE ROLE pulse LOGIN PASSWORD %s", (os.environ["PULSE_DB_PASS"],), admin=True)
    query("CREATE DATABASE pulse OWNER pulse", admin=True)
    return state


if __name__ == "__main__":
    print(json.dumps(dict(init=init, cluster=cluster, seed=seed, traffic=traffic,
                          verify=verify, rejoin=rejoin)[sys.argv[1]]()))
