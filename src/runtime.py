"""Compose entry points. All commands operate on the dedicated StockPulse database."""
from datetime import timedelta
import json
import logging
import os
from pathlib import Path
import sys
import time
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[1]
HEARTBEAT = Path("/tmp/stockpulse-heartbeat")
LOG = logging.getLogger("stockpulse")


def initialize():
    from src.agent.workflow import setup
    from src.api.main import transaction
    with transaction() as db:
        db.execute("SELECT pg_advisory_xact_lock(314159)")
        if not db.execute("SELECT to_regclass('ops.run') AS present").fetchone()["present"]:
            for number in ("01", "02", "04", "05", "08", "09", "12"):
                path, = (ROOT / "sql").glob(number + "_*.sql")
                # Keep every schema script in this single transaction.
                lines = path.read_text(encoding="utf-8").splitlines()
                db.execute("\n".join(s for s in lines if s not in ("BEGIN;", "COMMIT;")))
        db.execute("SELECT 1 FROM ops.retrain_job LIMIT 1")
        db.execute("CREATE TABLE IF NOT EXISTS ops.demo_state (stage text PRIMARY KEY)")
    setup()


def seed():
    if os.getenv("SCM_DEMO") != "1":
        return
    import httpx
    from tempfile import TemporaryDirectory
    from src.agent.workflow import connection
    from src.api.main import transaction
    from src.forecasting import compare, retrain, tracking

    dsn = os.environ["DATABASE_URL"]
    with transaction() as db:
        stages = {r["stage"] for r in db.execute("SELECT stage FROM ops.demo_state")}
        if "done" in stages:
            return
        if "data" not in stages:
            if db.execute("SELECT 1 FROM mdm.site LIMIT 1").fetchone():
                raise RuntimeError("Refusing to seed a non-empty database")
            db.execute((ROOT / "sql/15_compose_demo.sql").read_text(encoding="utf-8"))
            db.execute("INSERT INTO ops.demo_state VALUES ('data')")
        latest = db.execute("""SELECT run_id,as_of FROM ops.run WHERE site=903
                            AND day=(SELECT max(day) FROM ops.run WHERE site=903)
                            ORDER BY sku""").fetchall()

    client, exp = tracking.connect(tracking.DEFAULT_STORE)
    cutoff = latest[0]["as_of"] - timedelta(days=56)
    start, first = cutoff - timedelta(days=56), cutoff - timedelta(days=30)
    with TemporaryDirectory() as folder:
        out = Path(folder)
        result, audit = compare.run(dsn, start, first, 2, cutoff, out)
        result.update(parameters=dict(start=start, first=first, days=2, cutoff=cutoff),
                      settings={"lightgbm": dict(seed=42, synthetic=True)})
        (out / "metrics.json").write_text(json.dumps(result, default=str))
        (out / "audit.jsonl").write_text("".join(json.dumps(r, default=str)+"\n" for r in audit))
        entry = tracking.register(client, exp, out, result, audit, "lightgbm",
                                  "compose-" + cutoff.date().isoformat())
    uri = entry["uri"]
    if "champion" not in client.get_registered_model(retrain.NAME).aliases:
        client.set_registered_model_alias(retrain.NAME, "champion", uri.split("/")[-1])
    if retrain.current(client) != uri.split("/")[-1]:
        raise RuntimeError("Unexpected demo model")
    with transaction() as db:
        # Intentional historical error injection for two SKUs. Latest 28-day outputs are real.
        db.execute("""
          WITH history AS (
            SELECT run_id,sku,day,max(day) OVER ()-day AS age,
                   lead(demand) OVER (PARTITION BY sku ORDER BY day) AS actual
            FROM ops.run JOIN mart.daily USING(run_id) WHERE site=903
          )
          INSERT INTO ops.forecast
          SELECT run_id,day+1,%s,0,actual-CASE WHEN age<=28 AND sku IN (102,104)
                                            THEN 12 ELSE 0 END,actual+5
          FROM history WHERE age BETWEEN 1 AND 56 ON CONFLICT DO NOTHING
        """, (uri,))
    for row in latest:
        rid = row["run_id"]
        with connection() as db:
            retrain.forecast(db, client, rid)
        headers = {"Authorization": "Bearer " + os.environ["SCM_DEMO_PLANNER"],
                   "Idempotency-Key": str(uuid5(NAMESPACE_URL, f"stockpulse/demo/{rid}"))}
        response = httpx.post("http://api:8000/copilot", headers=headers, timeout=90,
                              json={"run_id": rid, "model_uri": uri})
        response.raise_for_status()
    with transaction() as db:
        db.execute("INSERT INTO ops.demo_state VALUES ('done')")


def scan():
    from src.api.main import transaction
    from src.monitoring.drift import monitor
    with transaction() as db:
        rows = db.execute("""
          WITH latest AS (
            SELECT DISTINCT ON (site,sku) run_id,status FROM ops.run WHERE as_of<=now()
            ORDER BY site,sku,day DESC,as_of DESC
          )
          SELECT DISTINCT run_id,model_uri FROM latest JOIN ops.forecast USING(run_id)
          WHERE status='READY' ORDER BY run_id,model_uri
        """).fetchall()
    results = [monitor(r["run_id"], r["model_uri"]) for r in rows]
    if any(any(reason.endswith("engine_error") for reason in r["reason"]) for r in results):
        raise RuntimeError("drift_engine_unavailable")
    return dict(status="OK", checked=len(results), alerts=sum(bool(r["signals"]) for r in results),
                held=sum(bool(r["reason"]) for r in results))


def tick(role):
    if role == "drift":
        return scan()
    from src.forecasting.retrain import run
    return run(os.environ["DATABASE_URL"])


def worker(role, interval):
    from src.monitoring.metrics import worker_metrics
    record = worker_metrics(interval) if os.getenv("SCM_METRICS") == "1" else None
    HEARTBEAT.unlink(missing_ok=True)
    while True:
        try:
            result = tick(role)
            print(json.dumps(result))
            if result["status"] == "HOLD":
                raise RuntimeError("retraining_held")
            HEARTBEAT.touch()
        except Exception as exc:
            LOG.warning("%s unavailable (%s), retrying", role, type(exc).__name__)
            HEARTBEAT.unlink(missing_ok=True)
            ok = False
        else:
            ok = True
        if record:
            try:
                record(ok)
            except Exception:
                LOG.warning("Worker observation dropped")
        time.sleep(interval if ok else min(30, interval))


if __name__ == "__main__":
    role = sys.argv[1]
    interval = max(60, int(os.getenv("POLL_SECONDS", "300")))
    if role == "init":
        initialize()
    elif role == "seed":
        seed()
    elif role == "health":
        raise SystemExit(0 if HEARTBEAT.exists() and
                         time.time() - HEARTBEAT.stat().st_mtime < interval + 180 else 1)
    elif role in ("drift", "retrain"):
        worker(role, interval)
    else:
        raise SystemExit("unknown role")
