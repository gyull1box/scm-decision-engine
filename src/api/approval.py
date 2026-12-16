"""PostgreSQL transaction boundary for StockPulse proposals and final decisions."""
from dataclasses import asdict
from typing import Literal

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.optimization.replenish import Rules, SPAN, recommend

MAX_ID = 2**63-1


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Create(Request):
    run_id: int = Field(gt=0, le=MAX_ID)
    model_uri: str = Field(min_length=1, max_length=256)
    fallback_uri: str | None = Field(default=None, min_length=1, max_length=256)


class Decision(Request):
    action: Literal["APPROVE", "EDIT", "REJECT"]
    reason: str = Field(min_length=1, max_length=500)
    final_ea: int | None = Field(default=None, gt=0, le=MAX_ID)

    @model_validator(mode="after")
    def validate_action(self):
        if (self.action == "EDIT") != (self.final_ea is not None):
            raise ValueError("Only EDIT requires final_ea")
        return self


def final_quantity(request, original, rules):
    if request.action == "REJECT":
        return 0
    qty = request.final_ea if request.action == "EDIT" else original
    if request.action == "EDIT" and qty == original:
        raise HTTPException(422, "unchanged_quantity")
    if (qty <= 0 or qty < rules.moq or qty % rules.pack or qty * rules.unit > rules.budget):
        raise HTTPException(422, "quantity_outside_constraints")
    return qty


def detail(db, pid):
    row = db.execute("SELECT * FROM ops.proposal_history WHERE id=%s", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "proposal_not_found")
    return row


def lock_route(db, run_id):
    route = db.execute("SELECT site,sku FROM ops.run WHERE run_id=%s", (run_id,)).fetchone()
    if not route:
        raise HTTPException(404, "run_not_found")
    # Same advisory lock as mart.close_day. Re-read state in READ COMMITTED after waiting.
    db.execute("SELECT pg_advisory_xact_lock(%s::int,%s::int)", (route["site"], route["sku"]))


def snapshot(db, run_id):
    row = db.execute("""
        SELECT i.*, clock_timestamp()<next_close AND as_of<=clock_timestamp() AS fresh
        FROM ops.order_inputs i
        WHERE i.run_id=%s AND i.status='READY' AND i.run_id=(
          SELECT r.run_id FROM ops.run r WHERE r.site=i.site AND r.sku=i.sku
          ORDER BY r.day DESC,r.as_of DESC LIMIT 1)
        """, (run_id,)).fetchone()
    if not row or not row["fresh"]:
        raise HTTPException(409, "stale_or_blocked_close")
    cost = row["unit_cost"]
    if not cost.is_finite() or cost <= 0 or cost != int(cost) or row["lead_days"] != 3:
        raise HTTPException(409, "unsupported_cost_or_lead_time")
    rules = Rules(pack=row["pack"], moq=row["moq"], unit=int(cost))
    try:
        rules.validate()
    except ValueError:
        raise HTTPException(409, "invalid_master") from None
    inputs = {k: row[k] for k in ("closing", "inbound", "backlog", "supplier", "reconstructed")}
    inputs.update(rules=asdict(rules), position=row["closing"]+row["inbound"]-row["backlog"])
    return row, inputs, rules


def order_key(row):
    return f"po/{row['site']}/{row['sku']}/{row['day']}"


def check_order(db, row):
    if db.execute("SELECT 1 FROM ops.outbox WHERE key=%s", (order_key(row),)).fetchone():
        raise HTTPException(409, "order_already_requested")


def forecast(db, row, uri):
    records = db.execute("""
        SELECT p10,p50,p90 FROM ops.forecast WHERE run_id=%s AND model_uri=%s
        AND target BETWEEN %s::date+1 AND %s::date+%s ORDER BY target
        """, (row["run_id"], uri, row["day"], row["day"], SPAN)).fetchall()
    if len(records) != SPAN:
        return None
    return [[float(record[k]) for k in ("p10", "p50", "p90")] for record in records]


def create(db, request, actor, key):
    lock_route(db, request.run_id)
    body = request.model_dump()
    prior = db.execute("SELECT * FROM ops.proposal WHERE request_key=%s", (key,)).fetchone()
    if prior:
        if prior["created_by"] != actor or prior["request_body"] != body:
            raise HTTPException(409, "idempotency_conflict")
        return detail(db, prior["id"])
    row, inputs, rules = snapshot(db, request.run_id)
    check_order(db, row)
    uri = request.model_uri
    points = forecast(db, row, uri)
    proposal = recommend(inputs["position"], None, points, rules=rules)
    if proposal.reason == "missing_or_invalid_quantiles" and request.fallback_uri:
        uri = request.fallback_uri
        points = forecast(db, row, uri)
        proposal = recommend(inputs["position"], None, points, rules=rules)
    if proposal.method == "cp_sat":
        inputs["forecast"] = points
    report = dict(inputs=inputs, result=asdict(proposal), requested_model=request.model_uri,
                  fallback=uri != request.model_uri)
    pid = db.execute("""
        INSERT INTO ops.proposal(run_id,version,model_uri,policy,qty_ea,report,expires_at,
                                 created_by,request_key,request_body)
        SELECT %s,coalesce(max(version),0)+1,%s,%s,%s,%s,
               least(clock_timestamp()+interval '24 hours',%s),%s,%s,%s
        FROM ops.proposal WHERE run_id=%s RETURNING id
        """, (request.run_id, uri, proposal.method, proposal.qty, Jsonb(report), row["next_close"],
              actor, key, Jsonb(body), request.run_id)).fetchone()["id"]
    return detail(db, pid)


def decide(db, pid, request, actor, key, version):
    lock_route(db, detail(db, pid)["run_id"])
    p = detail(db, pid)
    if p["version"] != version:
        raise HTTPException(409, "version_conflict")
    prior = db.execute("SELECT * FROM ops.feedback WHERE request_key=%s", (key,)).fetchone()
    if prior:
        if (prior["proposal_id"] == pid and prior["actor"] == actor
                and prior["action"] == request.action and prior["reason"] == request.reason
                and (request.action != "EDIT" or request.final_ea == prior["final_ea"])):
            return p
        raise HTTPException(409, "idempotency_conflict")
    if p["state"] != "PENDING":
        raise HTTPException(409, "not_pending")
    if p["created_by"] == actor:
        raise HTTPException(403, "self_approval_forbidden")
    row, inputs, rules = snapshot(db, p["run_id"])
    check_order(db, row)
    if request.action != "REJECT":
        inputs["forecast"] = forecast(db, row, p["model_uri"])
        if p["report"].get("inputs") != inputs:
            raise HTTPException(409, "inputs_changed")
    qty = final_quantity(request, p["qty_ea"], rules)
    saved = db.execute("""
        INSERT INTO ops.feedback(proposal_id,actor,action,final_ea,reason,decided_at,request_key)
        SELECT id,%s,%s,%s,%s,clock_timestamp(),%s FROM ops.proposal
        WHERE id=%s AND expires_at>clock_timestamp() RETURNING proposal_id
        """, (actor, request.action, qty, request.reason, key, pid)).fetchone()
    if not saved:
        raise HTTPException(409, "expired")
    if qty:
        payload = dict(proposal_id=pid, version=version, run_id=p["run_id"], site=p["site"],
                       sku=p["sku"], supplier=inputs["supplier"], qty_ea=qty, actor=actor,
                       unit_cost=rules.unit)
        db.execute("INSERT INTO ops.outbox(key,topic,payload) VALUES(%s,'po.requested',%s)",
                   (order_key(row), Jsonb(payload)))
    return detail(db, pid)
