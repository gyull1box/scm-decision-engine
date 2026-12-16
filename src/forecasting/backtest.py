"""Evaluate fixed-origin weekly forecasts against separately matured labels."""
import argparse
import json
import os
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .seasonal_naive import pinball_loss, predict, valid, wmape

SQL = (Path(__file__).resolve().parents[2] / "sql/06_seasonal_naive.sql").read_text(
    encoding="utf-8"
)


def evaluate(rows):
    audit = []
    actual, estimates = [], []
    for row in rows:
        forecast = predict(row)
        scored = forecast.value is not None and valid(row.get("actual"))
        if scored:
            actual.append(row["actual"])
            estimates.append(forecast.value)
        audit.append({**row, **asdict(forecast), "scored": scored})
    metrics = {
        "rows": len(audit),
        "scored": len(actual),
        "methods": dict(Counter(r["method"] for r in audit)),
        "wmape": wmape(actual, estimates) if actual else None,
        "pinball": {str(q): pinball_loss(actual, estimates, q) if actual else None
                    for q in (0.1, 0.5, 0.9)},
    }
    return metrics, audit


def run(dsn, first, days, cutoff):
    if first.utcoffset() is None or cutoff.utcoffset() is None or days < 1:
        raise ValueError("Specify aware timestamps and a positive origin count")
    if cutoff <= first + timedelta(days=days - 1):
        raise ValueError("Label cutoff must follow all origins")
    rows = []
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            for offset in range(days):
                params = {"origin": first + timedelta(days=offset), "label_as_of": cutoff}
                rows.extend(conn.execute(SQL, params).fetchall())
    except psycopg.OperationalError:
        return {"status": "hold", "reason": "database_unavailable"}, []
    metrics, audit = evaluate(rows)
    if not metrics["scored"]:
        metrics.update(status="hold", reason="no_scorable_rows")
    else:
        metrics["status"] = "ok"
    return metrics, audit


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--first", type=datetime.fromisoformat, required=True)
    parser.add_argument("--days", type=int, required=True)
    parser.add_argument("--cutoff", type=datetime.fromisoformat, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    args = parser.parse_args()
    metrics, audit = run(os.environ["DATABASE_URL"], args.first, args.days, args.cutoff)
    args.audit.parent.mkdir(parents=True, exist_ok=True)
    with args.audit.open("x", encoding="utf-8") as log:
        for row in audit:
            print(json.dumps(row, default=str), file=log)
        print(json.dumps({"summary": metrics}), file=log)
    print(json.dumps(metrics, indent=2))
    if metrics["status"] != "ok":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
