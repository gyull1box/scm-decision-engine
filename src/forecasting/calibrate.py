"""Train, calibrate, compare on held-out demand, and publish two matched MLflow runs."""
import argparse
import hashlib
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .backtest import SQL
from .compare import TRAIN
from .conformal import CalibratedModel, MIN_SAMPLES, evaluate, fit, metrics
from .quantiles import PARAMS, ROUNDS, QuantileModel
from .tracking import DEFAULT_STORE, POINTS, connect


def guard(earlier, later, boundary):
    # SQL selects labels at the boundary. Also reject target overlap per route.
    first_day = {}
    for r in later:
        key = r["site"], r["sku"]
        first_day[key] = min(r["target_day"], first_day.get(key, r["target_day"]))
    for r in earlier:
        target = first_day.get((r["site"], r["sku"]))
        if r["origin_at"] >= boundary or (target is not None and r["target_day"] >= target):
            raise ValueError("Temporal split overlap")


def write(path, data):
    path.write_text(json.dumps(data, indent=2, default=str, allow_nan=False), encoding="utf-8")


def run(dsn, start, calibration, first, days, cutoff, out):
    if (any(t.utcoffset() is None for t in (start, calibration, first, cutoff))
            or not start < calibration < first or days < 1
            or cutoff <= first + timedelta(days=days - 1)
            or (calibration-start) % timedelta(days=1) or (first-calibration) % timedelta(days=1)):
        raise ValueError("Invalid or misaligned daily split")
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            train = conn.execute(TRAIN, {"start": start, "first": calibration}).fetchall()
            cal = conn.execute(TRAIN, {"start": calibration, "first": first}).fetchall()
            test = []
            for i in range(days):
                test.extend(conn.execute(SQL, {"origin": first + timedelta(days=i),
                                               "label_as_of": cutoff}).fetchall())
    except psycopg.OperationalError:
        result = {"status": "hold", "reason": "database_unavailable"}
        write(out / "metrics.json", result)
        return result
    guard(train, cal, calibration)
    guard(train, test, calibration)
    guard(cal, test, first)
    base = QuantileModel.fit(train)
    profile = fit(base, cal)
    model = CalibratedModel(base, profile)
    result, audit = evaluate(model, test)
    result["parameters"] = dict(start=start, calibration=calibration, first=first,
                                days=days, cutoff=cutoff, target_coverage=0.8,
                                min_samples=MIN_SAMPLES, training_rows=base.training_rows,
                                calibration_rows=len(cal), group_by="site/sku/horizon",
                                num_boost_round=ROUNDS, **PARAMS)
    for point, booster in zip(POINTS, base.boosters):
        booster.save_model(str(out / (point + ".txt")))
    write(out / "profile.json", profile)
    write(out / "metrics.json", result)
    with (out / "audit.jsonl").open("w", encoding="utf-8") as log:
        for r in audit:
            print(json.dumps(r, default=str), file=log)
    by_horizon = {}
    for h in range(1, 29):
        subset = [r for r in audit if r["paired"] and r["horizon"] == h]
        by_horizon[h] = {key: metrics(subset, key) for key in ("before", "after")}
    write(out / "horizons.json", by_horizon)
    if result["status"] == "ok":
        restored = CalibratedModel.load(out)
        if any(restored.predict(r).quantiles != a["after"] for r, a in zip(test, audit, strict=True)):
            raise ValueError("Calibration replay failed")
    return result


def publish(out, store=DEFAULT_STORE):
    state = {"status": "pending", "runs": {}}
    try:
        report = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
        if report["status"] != "ok":
            raise ValueError("No matched forecasts")
        files = ["metrics.json", "audit.jsonl", "horizons.json", "profile.json",
                 "p10.txt", "p50.txt", "p90.txt"]
        digest = hashlib.sha256()
        for file in files:
            digest.update((out / file).read_bytes())
        batch = digest.hexdigest()
        state["batch"] = batch
        client, exp = connect(store)
        from mlflow.entities import Param, Metric
        for side in ("before", "after"):
            tags = {"batch": batch, "phase": side, "task": "calibration"}
            existing = client.search_runs([exp], filter_string=(
                f"tags.batch = '{batch}' AND tags.phase = '{side}' AND attributes.status = 'FINISHED'"))
            expected = dict(report[side], fallback_rows=report["fallback_rows"],
                            evaluation_rows=report["rows"])
            if existing:
                rid = existing[0].info.run_id
            else:
                rid = client.create_run(exp, run_name="LightGBM-CQR-" + side, tags=tags).info.run_id
                try:
                    params = dict(report["parameters"], correction=side == "after")
                    now = int(time.time() * 1000)
                    client.log_batch(rid, params=[Param(k, str(v)) for k, v in params.items()],
                                     metrics=[Metric(k, v, now, 0) for k, v in expected.items()])
                    for name in files:
                        if name == "profile.json" and side == "before":
                            continue
                        folder = "model" if name.endswith(".txt") or name == "profile.json" else "evaluation"
                        client.log_artifact(rid, str(out / name), artifact_path=folder)
                    client.set_terminated(rid, "FINISHED")
                except Exception:
                    client.set_terminated(rid, "FAILED")
                    raise
            if client.get_run(rid).data.metrics != expected:
                raise ValueError("MLflow readback mismatch")
            state["runs"][side] = rid
        state["status"] = "verified"
    except Exception as exc:
        state.update(error=type(exc).__name__, detail=str(exc)[:300])
    if out.is_dir():
        write(out / "tracking.json", state)
    return state


def main():
    parser = argparse.ArgumentParser()
    for name in ("start", "calibration", "first", "cutoff"):
        parser.add_argument("--" + name, type=datetime.fromisoformat)
    parser.add_argument("--days", type=int, default=28)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--retry", action="store_true")
    args = parser.parse_args()
    if not args.retry:
        if not all((args.start, args.calibration, args.first, args.cutoff)):
            parser.error("Specify --start, --calibration, --first and --cutoff")
        args.out.mkdir(parents=True, exist_ok=False)
        result = run(os.environ["DATABASE_URL"], args.start, args.calibration,
                     args.first, args.days, args.cutoff, args.out)
        print(json.dumps(result, default=str, indent=2))
        if result["status"] != "ok":
            raise SystemExit(2)
    state = publish(args.out)
    print(json.dumps(state, indent=2))
    if state["status"] != "verified":
        raise SystemExit(3)


if __name__ == "__main__":
    main()
