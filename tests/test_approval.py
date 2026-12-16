import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Barrier
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi import HTTPException
from psycopg.rows import dict_row
from pydantic import ValidationError

from src.api import approval
from src.api.main import app
from src.optimization.replenish import Rules


@pytest.fixture(autouse=True)
def auth(monkeypatch):
    users = {"planner": ("batch", "planner"), "reviewer": ("buyer", "approver"),
             "other": ("buyer2", "approver"), "self": ("batch", "approver")}
    monkeypatch.setenv("SCM_API_USERS", json.dumps({
        k*24: dict(actor=a, role=r) for k, (a, r) in users.items()}))


def call(path, data=None, user="reviewer", key=None, version=1):
    headers = {"Authorization": "Bearer " + user*24,
               "Idempotency-Key": str(key or uuid4()), "If-Match": f'"{version}"'}

    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            if data is None:
                return await client.get(path, headers=headers)
            return await client.post(path, headers=headers, json=data)
    return asyncio.run(request())


@pytest.mark.parametrize("action,qty", [("EDIT", None), ("EDIT", 0), ("EDIT", True),
                                        ("EDIT", "12"), ("REJECT", 12), ("APPROVE", 24)])
def test_schema(action, qty):
    with pytest.raises(ValidationError):
        approval.Decision(action=action, final_ea=qty, reason="test")


@pytest.mark.parametrize("q", [12, 25, 48, 612])
def test_qty_constraints(q):
    body = approval.Decision(action="EDIT", final_ea=q, reason="demand change")
    with pytest.raises(HTTPException) as exc:
        approval.final_quantity(body, 48, Rules(moq=24))
    assert exc.value.status_code == 422


def test_role_and_outage(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert call("/proposals", user="unknown").status_code == 401
    assert call("/proposals", dict(run_id=1, model_uri="m")).status_code == 403
    assert call("/proposals").status_code == 503
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    def offline(*a, **kw):
        raise psycopg.OperationalError("private DSN")
    monkeypatch.setattr(psycopg, "connect", offline)
    result = call("/proposals")
    assert result.status_code == 503 and "private" not in result.text
    monkeypatch.delenv("SCM_API_USERS")
    assert call("/proposals").status_code == 503


@pytest.fixture
def db(monkeypatch):
    url = os.getenv("API_TEST_URL")
    if not url:
        pytest.skip("requires isolated API_TEST_URL with sql/08_approval.sql")
    monkeypatch.setenv("DATABASE_URL", url)
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture
def run_id(db):
    site = 10000 + uuid4().int % 1000000000
    db.execute("INSERT INTO mdm.site(site,tz,cutoff) VALUES(%s,'UTC','00:00')", (site,))
    db.execute("INSERT INTO mdm.product VALUES(%s,'Test',12,24,500)", (site,))
    db.execute("INSERT INTO mdm.route VALUES(%s,%s,'vendor',3)", (site, site))
    rid = db.execute("""
        INSERT INTO ops.run(site,sku,day,as_of,status)
        VALUES(%s,%s,(now() AT TIME ZONE 'UTC')::date-1,now(),'READY') RETURNING run_id
        """, (site, site)).fetchone()["run_id"]
    db.execute("INSERT INTO mart.daily VALUES(%s,10,0,0,10,10,40,false)", (rid,))
    db.execute("""
        INSERT INTO ops.forecast
        SELECT run_id,day+n,'model',8,10,14 FROM ops.run CROSS JOIN generate_series(1,11) n
        WHERE run_id=%s
        """, (rid,))
    return rid


def create(rid, key=None, **kwargs):
    response = call("/proposals", dict(run_id=rid, model_uri="model") | kwargs, "planner", key)
    assert response.status_code == 201, response.text
    return response.json()


def decide(p, action="APPROVE", key=None, user="reviewer", **changes):
    return call(f"/proposals/{p['id']}/decision", dict(action=action, reason="검토 완료") | changes,
                user, key, p["version"])


def counts(db, p):
    return db.execute("""
        SELECT (SELECT count(*) FROM ops.feedback WHERE proposal_id=%s) AS decisions,
               (SELECT count(*) FROM ops.outbox WHERE topic='po.requested'
                 AND payload->>'proposal_id'=%s) AS orders
        """, (p["id"], str(p["id"]))).fetchone()


@pytest.mark.parametrize("action", ["APPROVE", "EDIT", "REJECT"])
def test_decisions_and_retries(db, run_id, action):
    key = uuid4()
    p = create(run_id, key)
    assert create(run_id, key)["id"] == p["id"]
    assert p["state"] == "PENDING" and p["qty_ea"] > 0
    assert decide(p, user="self").status_code == 403
    assert decide(p, actor="spoof").status_code == 422
    assert decide(p, "EDIT", final_ea=13).status_code == 422
    changes = {"final_ea": 120} if action == "EDIT" else {}
    key = uuid4()
    response = decide(p, action, key, **changes)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["actor"] == "buyer" and result["action"] == action
    assert result["reason"] == "검토 완료" and result["decided_at"]
    assert result["final_ea"] == {"APPROVE": p["qty_ea"], "EDIT": 120, "REJECT": 0}[action]
    assert decide(p, action, key, **changes).json() == result
    assert decide(p, action, key, reason="other", **changes).status_code == 409
    assert decide(p).status_code == 409
    assert counts(db, p) == dict(decisions=1, orders=int(action != "REJECT"))
    assert call(f"/proposals?run_id={run_id}").json() == [result]
    assert call(f"/proposals/{p['id']}").json() == result
    if action != "REJECT":
        assert call("/proposals", dict(run_id=run_id, model_uri="model"), "planner").status_code == 409
    print(action, p["qty_ea"], result["final_ea"], counts(db, p))


def test_simultaneous_approvals(db, run_id):
    p = create(run_id)
    gate = Barrier(8)
    def approve(i):
        gate.wait(timeout=10)
        return decide(p, user="other" if i % 2 else "reviewer").status_code
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(approve, range(8)))
    print("parallel", results, counts(db, p))
    assert sorted(results) == [200]+[409]*7
    assert counts(db, p) == dict(decisions=1, orders=1)


def test_supersession_and_expiry(db, run_id):
    old = create(run_id)
    new = create(run_id)
    assert new["version"] == 2
    assert decide(old).status_code == 409
    assert decide(dict(new, version=1)).status_code == 409
    db.execute("UPDATE ops.proposal SET expires_at=now() WHERE id=%s", (new["id"],))
    assert decide(new).status_code == 409
    assert [p["state"] for p in call(f"/proposals?run_id={run_id}").json()] == ["EXPIRED", "SUPERSEDED"]


def test_fallback_and_hold(db, run_id):
    hold = create(run_id, model_uri="absent")
    assert hold["state"] == "HOLD" and decide(hold).status_code == 409
    p = create(run_id, model_uri="absent", fallback_uri="model")
    assert p["report"]["fallback"] and p["model_uri"] == "model"
    assert decide(p).status_code == 200


def test_rollback_when_outbox_fails(db, run_id, monkeypatch):
    p = create(run_id)
    key = uuid4()
    with monkeypatch.context() as patch:
        def fail(payload):
            raise psycopg.OperationalError("outbox write failed")
        patch.setattr(approval, "Jsonb", fail)
        assert decide(p, key=key).status_code == 503
    assert counts(db, p) == dict(decisions=0, orders=0)
    assert decide(p, key=key).status_code == 200


def test_position_and_new_close(db, run_id):
    p = create(run_id)
    line = str(uuid4())
    db.execute("""INSERT INTO erp.purchase
                  SELECT %s,site,sku,now(),now()+interval '2 days',36
                  FROM ops.run WHERE run_id=%s""", (line, run_id))
    assert decide(p).json()["detail"] == "inputs_changed"
    db.execute("""INSERT INTO wms.movement
                  SELECT %s,site,sku,'IN',now(),now(),12,NULL,%s
                  FROM ops.run WHERE run_id=%s""", (line, line, run_id))
    p2 = create(run_id)
    assert p2["report"]["inputs"]["inbound"] == 24
    db.execute("""INSERT INTO ops.run(site,sku,day,as_of,status)
                  SELECT site,sku,day,clock_timestamp(),'BLOCKED' FROM ops.run WHERE run_id=%s""",
               (run_id,))
    assert decide(p2).status_code == 409
    assert call("/proposals", dict(run_id=run_id, model_uri="model"), "planner").status_code == 409


def test_same_key_race(db, run_id):
    p = create(run_id)
    key, gate = uuid4(), Barrier(4)
    def send(_):
        gate.wait(timeout=10)
        return decide(p, key=key)
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(send, range(4)))
    assert all(r.status_code == 200 and r.json() == responses[0].json() for r in responses)
    assert counts(db, p) == dict(decisions=1, orders=1)


def test_forecast_drift_and_order_slot(db, run_id):
    p = create(run_id)
    db.execute("UPDATE ops.forecast SET p90=20 WHERE run_id=%s", (run_id,))
    assert decide(p).json()["detail"] == "inputs_changed"
    updated = create(run_id)
    assert decide(updated).status_code == 200
    # A corrected close for the same business day must not produce a second PO.
    new = db.execute("""
        INSERT INTO ops.run(site,sku,day,as_of,status)
        SELECT site,sku,day,clock_timestamp(),'READY' FROM ops.run WHERE run_id=%s RETURNING run_id
        """, (run_id,)).fetchone()["run_id"]
    db.execute("INSERT INTO mart.daily VALUES(%s,10,0,0,10,10,44,false)", (new,))
    result = call("/proposals", dict(run_id=new, model_uri="model"), "planner")
    assert result.status_code == 409 and result.json()["detail"] == "order_already_requested"


def test_zero_and_solver_hold(db, run_id, monkeypatch):
    from src.optimization import replenish
    db.execute("UPDATE mart.daily SET closing=999 WHERE run_id=%s", (run_id,))
    no_order = create(run_id)
    assert no_order["state"] == "NO_ORDER" and decide(no_order).status_code == 409
    def timeout(*args):
        raise RuntimeError("UNKNOWN")
    monkeypatch.setattr(replenish, "solve", timeout)
    hold = create(run_id)
    assert hold["state"] == "HOLD" and hold["report"]["result"]["reason"].startswith("solver_failure")
    assert decide(hold, "EDIT", final_ea=12).status_code == 409
    assert counts(db, hold) == dict(decisions=0, orders=0)
