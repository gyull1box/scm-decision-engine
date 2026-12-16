"""Fixed-fit rolling-origin comparison on paired keys."""
import argparse
import json
import os
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .backtest import SQL
from .quantiles import FEATURES, LEVELS, PARAMS, ROUNDS, QuantileModel
from .seasonal_naive import pinball_loss, predict, valid, wmape

TRAIN = (Path(__file__).resolve().parents[2] / "sql/07_training.sql").read_text(encoding="utf-8")


def scores(pairs, key):
    if not pairs:
        return None
    y = [r["actual"] for r in pairs]
    point = [r[key][1] for r in pairs]
    return dict(wmape=wmape(y, point),
                pinball={str(q): pinball_loss(y, [r[key][i] for r in pairs], q)
                         for i, q in enumerate(LEVELS)})


def compare(model, rows):
    audit, seen = [], set()
    for row in rows:
        key = tuple(row[k] for k in ("origin_at", "site", "sku", "horizon"))
        if key in seen:
            raise ValueError("Duplicate evaluation key")
        seen.add(key)
        base = predict(row)
        result = model.predict(row)
        paired = (valid(row["actual"]) and base.value is not None
                  and result.method == "lightgbm")
        audit.append({**row, **asdict(result), "baseline": (base.value,) * 3,
                      "baseline_method": base.method, "paired": paired})
    pairs = [r for r in audit if r["paired"]]
    covered = sum(r["quantiles"][0] <= r["actual"] <= r["quantiles"][2] for r in pairs)
    return dict(status="ok" if pairs else "hold", training_rows=model.training_rows,
                model_status=model.reason, rows=len(audit), paired=len(pairs),
                interval_coverage=covered / len(pairs) if pairs else None,
                methods=dict(Counter(r["method"] for r in audit)),
                crossings=sum(r["crossed"] for r in audit),
                seasonal_naive=scores(pairs, "baseline"), lightgbm=scores(pairs, "quantiles")), audit


def run(dsn, start, first, days, cutoff, output=None):
    if any(d.utcoffset() is None for d in (start, first, cutoff)) or days < 1:
        raise ValueError("Specify aware timestamps and positive days")
    if not start < first or cutoff <= first + timedelta(days=days - 1):
        raise ValueError("Invalid training / evaluation boundaries")
    if (first - start) % timedelta(days=1):
        raise ValueError("Daily origin times must align")
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            training = conn.execute(TRAIN, {"start": start, "first": first}).fetchall()
            rows = []
            for i in range(days):
                params = {"origin": first + timedelta(days=i), "label_as_of": cutoff}
                rows.extend(conn.execute(SQL, params).fetchall())
    except psycopg.OperationalError:
        return {"status": "hold", "reason": "database_unavailable"}, []
    # Guard against accidental target overlap even if the SQL contract changes.
    anchors = {(r["site"], r["sku"]): r["anchor_day"] for r in rows if r["origin_at"] == first}
    if any(r["origin_at"] >= first or r["target_day"] > anchors[r["site"], r["sku"]]
           for r in training):
        raise ValueError("Training/test overlap")
    model = QuantileModel.fit(training)
    if output is not None:
        for level, booster in zip(LEVELS, model.boosters):
            booster.save_model(str(output / f"p{int(level * 100)}.txt"))
    return compare(model, rows)


def main():
    parser = argparse.ArgumentParser()
    for name in ("start", "first", "cutoff"):
        parser.add_argument("--" + name, type=datetime.fromisoformat, required=True)
    parser.add_argument("--days", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--track", action="store_true", help="Publish to local MLflow after export")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    metrics, audit = run(os.environ["DATABASE_URL"], args.start, args.first, args.days,
                         args.cutoff, args.out)
    with (args.out / "audit.jsonl").open("w", encoding="utf-8") as log:
        for row in audit:
            print(json.dumps(row, default=str), file=log)
    settings = {
        "seasonal_naive": {"period_days": 7, "fallback": "same_dow_mean,mean_7,mean_28,hold"},
        "lightgbm": {**PARAMS, "alpha": LEVELS, "num_boost_round": ROUNDS,
                     "features": FEATURES, "fallback": "seasonal_naive"},
    }
    report = json.dumps({**metrics, "parameters": vars(args), "settings": settings},
                        default=str, indent=2)
    (args.out / "metrics.json").write_text(report, encoding="utf-8")
    print(report)
    if metrics["status"] != "ok":
        raise SystemExit(2)
    if args.track:
        from .tracking import publish
        result = publish(args.out)
        print(json.dumps(result, indent=2))
        if result["status"] != "verified":
            raise SystemExit(3)


if __name__ == "__main__":
    main()
