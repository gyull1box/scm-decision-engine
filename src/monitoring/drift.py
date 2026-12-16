"""Compare two non-overlapping four-week windows after daily close."""
import argparse
import json
import logging
import math
import os
from pathlib import Path
from statistics import fmean

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from src.api.main import transaction

SQL = (Path(__file__).resolve().parents[2] / "sql/11_drift.sql").read_text(encoding="utf-8")
LOG = logging.getLogger(__name__)
ALPHA = 0.005


def ks(before, after):
    os.environ.setdefault("DO_NOT_TRACK", "1")
    import pandas as pd
    from evidently import Report
    from evidently.metrics import ValueDrift

    metric = ValueDrift(column="value", method="ks", threshold=ALPHA)
    result = Report([metric]).run(reference_data=pd.DataFrame({"value": before}),
                                  current_data=pd.DataFrame({"value": after}))
    p = float(result.dict()["metrics"][0]["value"])
    if not 0 <= p <= 1:
        raise ValueError("invalid KS result")
    return p


def evaluate(rows):
    out = dict(signals=[], reason=[], alpha=ALPHA, window=28)
    if (not rows or any(not isinstance(r, dict) for r in rows)
            or [r.get("age") for r in rows] != list(range(55, -1, -1))):
        return dict(out, reason=["invalid_window"], status="HOLD")
    for field, signal in (("stock", "DATA"), ("residual", "CONCEPT")):
        windows = []
        for group in (rows[:28], rows[28:]):
            values = [r.get(field) for r in group]
            windows.append([float(v) for v in values if type(v) in (int, float)
                            and math.isfinite(v) and (field != "stock" or v > 0)])
        before, after = windows
        stats = out[field] = dict(n_ref=len(before), n_cur=len(after))
        if min(map(len, windows)) < 21:
            out["reason"].append(field + "_insufficient")
            continue
        try:
            p = ks(before, after)
        except Exception:
            LOG.exception("Evidently check failed for %s", field)
            out["reason"].append(field + "_engine_error")
            continue
        old, new = (fmean(map(abs, values)) for values in windows)
        stats.update(p=p, before=old, after=new)
        if p < ALPHA and (field == "stock" or new - old >= max(1, old * 0.25)):
            out["signals"].append(signal)
    out["status"] = "DRIFT" if out["signals"] else ("HOLD" if out["reason"] else "NORMAL")
    return out


def monitor(run_id, model):
    with transaction() as db:
        rows = db.execute(SQL, {"run": run_id, "model": model}).fetchall()
    if not rows:
        raise HTTPException(409, "ready_close_required")
    evidence = dict(evaluate(rows), model=model)
    if evidence["signals"]:
        try:
            from src.agent.drift import review
            evidence["report"] = review(evidence)
            evidence["source"] = "langgraph"
        except Exception:
            LOG.exception("Drift review unavailable")
            evidence.update(report="코파일럿 연결 실패 · 담당자가 직접 검토하세요.", source="fallback")
    if evidence["status"] != "NORMAL":
        with transaction() as db:
            db.execute("""
                INSERT INTO ops.alert(run_id, kind, evidence)
                VALUES (%s, %s, %s)
                ON CONFLICT (run_id,kind) DO UPDATE SET evidence=excluded.evidence,
                    created_at=clock_timestamp()
                WHERE ops.alert.evidence IS DISTINCT FROM excluded.evidence
                  AND (ops.alert.evidence->>'status'<>'DRIFT' OR excluded.evidence->>'status'='DRIFT')
            """, (run_id, "DRIFT:" + model, Jsonb(evidence)))
    else:
        with transaction() as db:
            db.execute("""UPDATE ops.alert SET evidence=%s, created_at=clock_timestamp()
                          WHERE run_id=%s AND kind=%s AND evidence->>'status'<>'NORMAL'""",
                       (Jsonb(evidence), run_id, "DRIFT:" + model))
    return evidence


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("run", type=int)
    cli.add_argument("model")
    args = cli.parse_args()
    print(json.dumps(monitor(args.run, args.model), ensure_ascii=False))
