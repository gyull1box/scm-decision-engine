from uuid import uuid4

import httpx
import pytest

from src.agent import analysis, workflow
from test_approval import auth, call, counts, db, decide, run_id


@pytest.mark.parametrize("n,median,demand,want", [
    (3, 10, 100, "INSUFFICIENT_HISTORY"), (4, 0, 19, "NORMAL"), (8, 0, 20, "SURGE"),
    (8, 30, 59, "NORMAL"), (8, 30, 60, "SURGE"), (5, None, 20, "INSUFFICIENT_HISTORY")])
def test_signal(n, median, demand, want):
    assert analysis.signal(dict(samples=n, median=median, demand=demand)) == want


def test_delay_and_cost():
    inputs = dict(closing=0, backlog=0, forecast=[[1, 2, 3]]*11,
                  rules=dict(fixed=10, delay=10, holding=1, expedite=1))
    p = dict(state="PENDING", report={"inputs": inputs}, qty_ea=22)
    sims = analysis.scenarios(p)
    assert sims["none"]["p50"] == {"peak_shortage": 22, "loss": 1320}
    assert sims["standard"]["p50"] == {"peak_shortage": 6, "loss": 186}
    assert sims["expedited"]["p50"]["peak_shortage"] == 4
    assert not analysis.scenarios(dict(p, state="HOLD"))
    inputs["forecast"] = []
    assert not analysis.scenarios(p)


@pytest.mark.parametrize("response", ["offline", "bad", "promo", "inbound"])
def test_local_model_fallback(response, monkeypatch):
    monkeypatch.setenv("SCM_OLLAMA_MODEL", "mock")
    def generate(url, **kw):
        assert "secret" not in str(kw)
        if response == "offline":
            raise httpx.ConnectError("offline")
        import json
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"response": json.dumps({"focus": response})})
    monkeypatch.setattr(httpx, "post", generate)
    message, source = analysis.focus({"promos": ["secret"]}, {"inbound": 0})
    assert message == analysis.FOCUS["promo"]
    assert source == ("ollama_selection" if response == "promo" else "template_fallback")


@pytest.fixture
def case(db, run_id, monkeypatch):
    monkeypatch.delenv("SCM_OLLAMA_MODEL", raising=False)
    workflow.setup()
    db.execute("UPDATE mart.daily SET demand=70,gross=70,net_sales=70 WHERE run_id=%s", (run_id,))
    db.execute("""
      WITH ins AS (
        INSERT INTO ops.run(site,sku,day,as_of,status)
        SELECT site,sku,day-n*7,as_of-n*interval '7 days','READY'
        FROM ops.run CROSS JOIN generate_series(1,8) n WHERE run_id=%s RETURNING run_id
      ) INSERT INTO mart.daily SELECT run_id,20,0,0,20,20,10,false FROM ins
    """, (run_id,))
    db.execute("""
      INSERT INTO mdm.promotion
      SELECT 'promo-'||site,site,sku,daterange(day,day+1),as_of,0.2 FROM ops.run WHERE run_id=%s
    """, (run_id,))
    db.execute("""
      INSERT INTO mdm.external_event
      SELECT 'event-'||site||'-'||n,site,as_of+n*interval '1 day',daterange(day,day+1),
             'local://demo','festival' FROM ops.run CROSS JOIN generate_series(0,1) n
      WHERE run_id=%s
    """, (run_id,))
    return uuid4()


def start(rid, key, model="model"):
    return call("/copilot", dict(run_id=rid, model_uri=model), "planner", key)


@pytest.mark.parametrize("action", ["APPROVE", "EDIT", "REJECT"])
def test_wait_and_resume(case, db, run_id, action):
    response = start(run_id, case)
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["status"] == "WAITING"
    assert state["evidence"]["median"] == 20
    assert len(state["evidence"]["events"]) == len(state["evidence"]["promos"]) == 1
    assert "70 EA" in state["reports"]["rationale"]
    assert "경영진" in state["reports"]["executive"]
    assert state["reports"]["source"] == "template"
    p = state["proposal"]
    assert start(run_id, case).json()["proposal"]["id"] == p["id"]
    assert start(run_id, case, "changed").status_code == 409
    assert call(f"/copilot/{case}/resume", {}).status_code == 409
    assert counts(db, p) == {"decisions": 0, "orders": 0}
    result = decide(p, action, **({"final_ea": 120} if action == "EDIT" else {}))
    assert result.json()["copilot"]["status"] == action, result.text
    saved = call(f"/copilot/{case}").json()
    assert saved["proposal"]["state"] == action
    assert saved["decision"]["final_ea"] == result.json()["final_ea"]
    assert call(f"/copilot/{case}/resume", {}).json() == saved
    assert counts(db, p) == {"decisions": 1, "orders": int(action != "REJECT")}
    print("resumed", action, saved["decision"]["final_ea"])


def test_no_surge(case, db, run_id):
    db.execute("UPDATE mart.daily SET demand=21,gross=21,net_sales=21 WHERE run_id=%s", (run_id,))
    assert start(run_id, case).json()["status"] == "NORMAL"
    assert not call(f"/proposals?run_id={run_id}").json()


def test_short_history(db, run_id):
    workflow.setup()
    assert start(run_id, uuid4()).json()["status"] == "INSUFFICIENT_HISTORY"


def test_no_forecast(case, db, run_id):
    state = start(run_id, case, "absent").json()
    assert state["status"] == "HOLD" and not state["simulation"]
    assert counts(db, state["proposal"]) == {"decisions": 0, "orders": 0}


def test_expired_cannot_issue_po(case, db, run_id):
    p = start(run_id, case).json()["proposal"]
    db.execute("UPDATE ops.proposal SET expires_at=now() WHERE id=%s", (p["id"],))
    assert decide(p).status_code == 409
    assert call(f"/copilot/{case}/resume", {}).json()["status"] == "EXPIRED"
    assert counts(db, p) == {"decisions": 0, "orders": 0}


def test_resume_after_failure(case, db, run_id, monkeypatch):
    p = start(run_id, case).json()["proposal"]
    with monkeypatch.context() as patch:
        def offline(*a, **k):
            raise RuntimeError("offline")
        patch.setattr(workflow, "execute", offline)
        assert decide(p).json()["copilot"]["status"] == "RESUME_PENDING"
    assert call(f"/copilot/{case}/resume", {}).json()["status"] == "APPROVE"
    assert counts(db, p) == {"decisions": 1, "orders": 1}
