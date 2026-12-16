"""Local single-registry worker. Only the champion alias is used for deployment."""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import tracking
from .backtest import SQL
from .compare import compare, scores
from .quantiles import FEATURES, PARAMS, ROUNDS, QuantileModel
from .seasonal_naive import valid

NAME = tracking.NAMES["lightgbm"]
ROOT = tracking.ROOT
EVENTS = (ROOT / "sql/13_retrain_events.sql").read_text(encoding="utf-8")
TRAIN = (ROOT / "sql/14_retrain_rows.sql").read_text(encoding="utf-8")
DAY = timedelta(days=1)
LOG = logging.getLogger(__name__)


def triggered(counts):
    edits = counts.get("EDIT", 0) + counts.get("REJECT", 0)
    total = edits + counts.get("APPROVE", 0)
    return counts.get("DRIFT", 0) > 0 or (total >= 5 and edits / total >= 0.30)


def promote(old, new):
    for metrics in (old, new):
        if not all(valid(metrics.get(k)) for k in ("wmape", "pinball", "coverage")):
            return False
        if metrics["coverage"] > 1:
            return False
    return (old["wmape"] > 0 and new["wmape"] <= old["wmape"] * 0.99
            and new["pinball"] <= old["pinball"]
            and abs(new["coverage"] - 0.8) <= min(0.15, abs(old["coverage"] - 0.8) + 0.03))


def metrics(rows, field):
    result = scores(rows, field)
    if not result or result["wmape"] is None:
        raise ValueError("undefined_wmape")
    return dict(wmape=result["wmape"], pinball=sum(result["pinball"].values()) / 3,
                coverage=sum(r[field][0] <= r["actual"] <= r[field][2] for r in rows) / len(rows),
                **{"loss_" + q: v for q, v in result["pinball"].items()})


def load(client, version):
    import mlflow
    item = client.get_model_version(NAME, str(version))
    run = client.get_run(item.run_id)
    if item.tags.get("validation") != "verified" or run.info.status != "FINISHED":
        raise ValueError("unverified_model")
    model = mlflow.pyfunc.load_model(f"models:/{NAME}/{item.version}")
    if len(model.unwrap_python_model().model.boosters) != 3:
        raise ValueError("invalid_boosters")
    return model, run.data.params


def dataset(db, cutoff):
    first = cutoff - 28 * DAY
    start = first - 180 * DAY
    training = db.execute(TRAIN, dict(first=first, start=start)).fetchall()
    evaluation = []
    for i in range(28):
        params = dict(origin=first + i * DAY, label_as_of=cutoff)
        evaluation.extend(r for r in db.execute(SQL, params) if r["horizon"] <= 28 - i)
    anchors = {(r["site"], r["sku"]): r["anchor_day"] for r in evaluation if r["origin_at"] == first}
    if (not anchors or len(evaluation) != 406 * len(anchors)
            or any(not valid(r["actual"]) for r in evaluation)
            or any(r["origin_at"] >= first or r["target_day"] > anchors[r["site"], r["sku"]]
                   for r in training)):
        raise ValueError("incomplete_or_overlapping_data")
    return training, evaluation, dict(start=start, first=first, days=28, cutoff=cutoff)


def infer(model, rows):
    import pandas as pd
    fields = (*FEATURES, "seasonal_qty", "history_status")
    frame = pd.DataFrame([{k: r[k] for k in fields} for r in rows])
    for pred in model.predict(frame).to_dict("records"):
        points = [float(pred[k]) for k in tracking.POINTS]
        if pred["method"] != "lightgbm" or not all(map(valid, points)) or points != sorted(points):
            raise ValueError("incumbent_fallback")
        yield points


def forecast(db, client, rid):
    version = current(client)
    model, params = load(client, version)
    uri = f"models:/{NAME}/{version}"
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        anchor = db.execute("""SELECT as_of FROM ops.run WHERE run_id=%s
                               AND status='READY' AND as_of<=now()""", (rid,)).fetchone()
        if not anchor:
            raise ValueError("missing_anchor")
        if datetime.fromisoformat(params["cutoff"]) > anchor["as_of"]:
            raise ValueError("model_newer_than_origin")
        rows = [r for r in db.execute(SQL, dict(origin=anchor["as_of"], label_as_of=None))
                if r["anchor_run_id"] == rid]
        if len(rows) != 28:
            raise ValueError("missing_features")
        for row, points in zip(rows, infer(model, rows), strict=True):
            db.execute("""INSERT INTO ops.forecast(run_id,target,model_uri,p10,p50,p90)
                          VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                       (rid, row["target_day"], uri, *points))
    return dict(status="FORECAST", run_id=rid, model_uri=uri)


def train(client, experiment, db, cutoff, version, counts, batch):
    model, params = load(client, version)
    if datetime.fromisoformat(params["first"]) >= cutoff - 28 * DAY:
        raise ValueError("incumbent_training_overlap")
    training, evaluation, split = dataset(db, cutoff)
    candidate = QuantileModel.fit(training)
    report, rows = compare(candidate, evaluation)
    if report["paired"] != len(rows) or candidate.training_rows != len(training):
        raise ValueError("candidate_fallback_or_invalid_rows")
    for row, points in zip(rows, infer(model, evaluation), strict=True):
        row["incumbent"] = points
    old, new = metrics(rows, "incumbent"), metrics(rows, "quantiles")
    weighted = Counter(r["feedback"] for r in training if r["feedback"])
    decision = "PREPARED" if promote(old, new) else "RETAINED"
    result = dict(champion=version, incumbent=old, challenger=new, events=dict(counts),
                  weighted_rows=dict(weighted), paired=len(rows), training_rows=len(training))
    report.update(parameters=split, settings={"lightgbm": dict(PARAMS, rounds=ROUNDS,
                  champion=version, feedback=json.dumps(weighted), window="triangular_28")},
                  comparison=result)
    with TemporaryDirectory() as directory:
        out = Path(directory)
        for name, booster in zip(tracking.POINTS, candidate.boosters, strict=True):
            booster.save_model(str(out / (name + ".txt")))
        (out / "metrics.json").write_text(json.dumps(report, default=str), encoding="utf-8")
        with (out / "audit.jsonl").open("w", encoding="utf-8") as stream:
            for row in rows:
                print(json.dumps(row, default=str), file=stream)
        saved = tracking.register(client, experiment, out, report, rows, "lightgbm", batch)
    for prefix, values in (("incumbent", old), ("candidate", new)):
        for metric, value in values.items():
            client.log_metric(saved["run_id"], prefix + "_" + metric, value)
    result.update(candidate=saved["uri"].split("/")[-1], run_id=saved["run_id"])
    client.set_tag(saved["run_id"], "gate", "passed" if decision == "PREPARED" else "failed")
    return result, decision


def current(client):
    return str(client.get_model_version_by_alias(NAME, "champion").version)


def deploy(db, client, job, rollback=False):
    old, new = job["champion"], job["candidate"]
    if rollback:
        old, new = new, old
    status = "ROLLED_BACK" if rollback else "PROMOTED"
    load(client, new)
    active = current(client)
    if active not in (old, new):
        raise ValueError("alias_changed")
    if active != new:
        client.set_registered_model_alias(NAME, "champion", new)
    if current(client) != new:
        raise ValueError("alias_not_confirmed")
    db.execute("UPDATE ops.retrain_job SET status=%s, changed_at=now() WHERE batch=%s",
               (status, job["batch"]))
    return dict(job["result"], status=status, active=new)


def cycle(db, client, experiment, registry, cutoff, rollback, bootstrap):
    if bootstrap:
        if "champion" in client.get_registered_model(NAME).aliases:
            raise ValueError("already_initialized")
        load(client, bootstrap)
        client.set_registered_model_alias(NAME, "champion", str(bootstrap))
        return dict(status="INITIALIZED", active=current(client))
    pending = db.execute("""SELECT * FROM ops.retrain_job WHERE registry=%s
                            AND status IN ('PREPARED','REVERTING')""", (registry,)).fetchone()
    if pending:
        if rollback and pending["status"] == "PREPARED":
            db.execute("UPDATE ops.retrain_job SET status='REVERTING' WHERE batch=%s",
                       (pending["batch"],))
            return deploy(db, client, pending, True)
        return deploy(db, client, pending, pending["status"] == "REVERTING")
    version = current(client)
    if rollback:
        job = db.execute("""UPDATE ops.retrain_job SET status='REVERTING'
                            WHERE registry=%s AND candidate=%s AND status='PROMOTED'
                            RETURNING *""", (registry, version)).fetchone()
        if not job:
            raise ValueError("no_previous_champion")
        return deploy(db, client, job, True)
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        signals = db.execute(EVENTS, dict(registry=registry, cutoff=cutoff,
                            model=f"models:/{NAME}/{version}")).fetchall()
        counts = Counter(r["action"] for r in signals)
        if not triggered(counts):
            return dict(status="SKIPPED", events=dict(counts), active=version)
        keys = [r["event"] for r in signals]
        batch = hashlib.sha256(json.dumps([registry, version, keys, cutoff.isoformat()]).encode()).hexdigest()
        result, status = train(client, experiment, db, cutoff, version, counts, batch)
        job = db.execute("""INSERT INTO ops.retrain_job
            (batch,registry,champion,candidate,events,result,status)
            VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (batch, registry, version, result["candidate"], keys, Jsonb(result), status)).fetchone()
    # Commit the deployment intent before touching the external alias.
    if status == "PREPARED":
        return deploy(db, client, job)
    return dict(result, status=status, active=version)


def run(dsn, store=tracking.DEFAULT_STORE, *, cutoff=None, rollback=False, bootstrap=None,
        forecast_run=None):
    try:
        cutoff = cutoff or datetime.now(timezone.utc).replace(microsecond=0)
        if not dsn or cutoff.utcoffset() is None or cutoff > datetime.now(timezone.utc):
            raise ValueError("invalid_config")
        store = Path(store).resolve()
        registry = os.getenv("SCM_MLFLOW_URI") or store.as_uri()
        with psycopg.connect(dsn, row_factory=dict_row, autocommit=True, connect_timeout=5) as db:
            if not db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS ok",
                              ("retrain/" + registry,)).fetchone()["ok"]:
                return dict(status="BUSY")
            client, experiment = tracking.connect(store)
            if forecast_run is not None:
                return forecast(db, client, forecast_run)
            return cycle(db, client, experiment, registry, cutoff, rollback, bootstrap)
    except Exception as exc:
        reason = str(exc) if type(exc) is ValueError and str(exc).isidentifier() else type(exc).__name__
        LOG.warning("Retraining held (%s)", reason)
        return dict(status="HOLD", reason=reason)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--store", type=Path, default=tracking.DEFAULT_STORE)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--bootstrap", type=int)
    mode.add_argument("--forecast-run", type=int)
    mode.add_argument("--rollback", action="store_true")
    mode.add_argument("--cutoff", type=datetime.fromisoformat)
    mode.add_argument("--watch", type=int, metavar="SECONDS")
    args = cli.parse_args()
    if args.watch is not None and args.watch < 60:
        cli.error("minimum interval is 60 seconds")
    while True:
        response = run(os.getenv("DATABASE_URL"), args.store, cutoff=args.cutoff,
                       rollback=args.rollback, bootstrap=args.bootstrap, forecast_run=args.forecast_run)
        print(json.dumps(response), flush=True)
        if not args.watch:
            raise SystemExit(2 if response["status"] == "HOLD" else 0)
        time.sleep(args.watch)
