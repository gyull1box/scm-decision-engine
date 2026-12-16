"""Read-only dashboard queries. Never use historical simulation KPIs as live KPIs."""
import json
import math
import os
from datetime import timedelta
from pathlib import Path

from fastapi import HTTPException

from .approval import detail

ROOT = Path(__file__).resolve().parents[2]


def overview(db, pid, user):
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    stats = db.execute("""
        SELECT count(*) FILTER (WHERE state='PENDING') AS pending,
               count(*) FILTER (WHERE action IS NOT NULL) AS decided,
               count(*) FILTER (WHERE action='EDIT') AS edited,
               count(*) FILTER (WHERE action='REJECT') AS rejected,
               clock_timestamp() AS fetched_at
        FROM ops.proposal_history
    """).fetchone()
    options = db.execute("""
        SELECT h.id,h.site,h.sku,h.day,h.state,m.name
        FROM ops.proposal_history h JOIN mdm.product m USING(sku)
        ORDER BY (h.state='PENDING') DESC,h.id DESC LIMIT 100
    """).fetchall()
    alerts = db.execute("""
        SELECT a.alert_id,r.site,r.sku,r.day,a.evidence,a.created_at,
               (SELECT max(id) FROM ops.proposal p WHERE p.run_id=r.run_id) AS proposal_id
        FROM ops.alert a JOIN ops.run r USING(run_id)
        WHERE a.kind='DEMAND_SURGE' ORDER BY a.created_at DESC LIMIT 30
    """).fetchall()
    drift = db.execute("""
        SELECT a.alert_id,a.run_id,r.site,r.sku,r.day,a.evidence,a.created_at
        FROM ops.alert a JOIN ops.run r USING(run_id)
        WHERE a.kind LIKE 'DRIFT:%' AND a.evidence->>'status' IN ('DRIFT','HOLD')
        ORDER BY a.created_at DESC LIMIT 30
    """).fetchall()
    result = dict(stats=stats, drift=drift, user={k: user[k] for k in ("actor", "role")},
                  options=options, alerts=alerts, proposal=None)
    if not options and pid is None:
        return result
    p = detail(db, pid or options[0]["id"])
    context = db.execute("""
        SELECT r.as_of,m.name,d.demand,d.closing,c.thread_id
        FROM ops.run r JOIN mdm.product m USING(sku) JOIN mart.daily d USING(run_id)
        LEFT JOIN ops.copilot_case c ON c.proposal_id=%s
        WHERE r.run_id=%s
    """, (p["id"], p["run_id"])).fetchone()
    if not context:
        raise HTTPException(503, "missing_run_context")
    history = db.execute("""
        WITH latest AS (
          SELECT DISTINCT ON (day) day,run_id,status FROM ops.run
          WHERE site=%s AND sku=%s AND day BETWEEN %s::date-13 AND %s AND as_of<=%s
          ORDER BY day,as_of DESC
        )
        SELECT days.day::date AS day,d.demand
        FROM generate_series(%s::date-13,%s::date,'1 day') days(day)
        LEFT JOIN latest l ON l.day=days.day::date
        LEFT JOIN mart.daily d ON d.run_id=l.run_id AND l.status='READY'
        ORDER BY days.day
    """, (p["site"], p["sku"], p["day"], p["day"], context["as_of"],
          p["day"], p["day"])).fetchall()
    # Frozen 11-day inputs used by the optimizer, including any fallback model.
    points = p["report"].get("inputs", {}).get("forecast") or []
    forecast = [dict(day=p["day"]+timedelta(days=i), p10=q[0], p50=q[1], p90=q[2])
                for i, q in enumerate(points, 1)]
    result.update(proposal=p, context=context, history=history, forecast=forecast)
    return result


def policy_snapshot():
    path = Path(os.getenv("SCM_POLICY_FILE", ROOT / "docs/replenishment-results.json"))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw["status"] != "ok":
            raise ValueError
        # Return only the public comparison fields.
        fields = ("otd", "turns", "total", "holding", "delay", "ordering", "cogs", "expedite")
        data = {name: {k: raw[name][k] for k in fields} for name in ("periodic", "before", "after")}
        if (type(raw["paths"]) is not int or raw["paths"] <= 0
                or any(row["otd"] > 1 for row in data.values())
                or any(type(v) not in (float, int) or not math.isfinite(v) or v < 0
                       for row in data.values() for v in row.values())):
            raise ValueError
    except (OSError, TypeError, KeyError, ValueError, OverflowError):
        raise HTTPException(503, "policy_snapshot_unavailable") from None
    return {"paths": raw["paths"], "policies": data, "source": "simulation"}
