import pytest
from streamlit.testing.v1 import AppTest

from dashboard import client
from src.agent import drift as agent
from src.monitoring import drift
from test_approval import auth, call, db, run_id


def samples(stock=0, error=0):
    return [dict(age=i, stock=100 + i % 7 + stock * (i < 28),
                 residual=i % 7 - 3 + error * (i < 28)) for i in range(55, -1, -1)]


@pytest.mark.parametrize("stock,error,expected", [
    (0, 0, []), (80, 0, ["DATA"]), (0, 15, ["CONCEPT"]), (80, 15, ["DATA", "CONCEPT"])])
def test_injection(stock, error, expected):
    out = drift.evaluate(samples(stock, error))
    print(stock, error, out)
    assert not out["reason"]
    assert out["signals"] == expected
    assert out["status"] == ("DRIFT" if expected else "NORMAL")


def test_invalid():
    assert drift.evaluate([])["status"] == "HOLD"
    assert drift.evaluate([None])["status"] == "HOLD"
    rows = samples()
    for row in rows[:8]:
        row.update(stock=None, residual=float("nan"))
    out = drift.evaluate(rows)
    assert out["status"] == "HOLD" and len(out["reason"]) == 2


def test_engine_error(monkeypatch):
    def failed(*args):
        raise RuntimeError
    monkeypatch.setattr(drift, "ks", failed)
    assert drift.evaluate(samples())["reason"] == ["stock_engine_error", "residual_engine_error"]


def test_partial():
    rows = samples(stock=80)
    for row in rows:
        row["residual"] = None
    out = drift.evaluate(rows)
    assert out["signals"] == ["DATA"] and out["reason"] == ["residual_insufficient"]


def test_end_to_end(db, run_id, monkeypatch):
    path = "/monitor/drift"
    body = dict(run_id=run_id, model_uri="model")
    assert call(path, body).status_code == 403
    assert call(path, body, "planner").json()["status"] == "HOLD"
    db.execute("""
        WITH data AS (
          INSERT INTO ops.run(site,sku,day,as_of,status)
          SELECT site,sku,day-i,as_of-i*interval '1 day','READY'
          FROM ops.run CROSS JOIN generate_series(1,56) i WHERE run_id=%s
          RETURNING run_id,day
        )
        INSERT INTO mart.daily
        SELECT run_id,50,0,0,50,50,100+(day-r.anchor+56)%%7+
               CASE WHEN day>=r.anchor-28 THEN 80 ELSE 0 END,false
        FROM data CROSS JOIN (SELECT day AS anchor FROM ops.run WHERE run_id=%s) r
    """, (run_id, run_id))
    db.execute("""
        INSERT INTO ops.forecast
        SELECT x.run_id,x.day+1,'model',0,
          CASE WHEN x.day>=a.day-28 THEN 35 ELSE 50 END,60
        FROM ops.run a JOIN ops.run x USING(site,sku)
        WHERE a.run_id=%s AND x.day<a.day
    """, (run_id,))
    out = call(path, body, "planner").json()
    print("postgres", out)
    assert out["signals"] == ["DATA", "CONCEPT"] and out["source"] == "langgraph"
    assert call(path, body, "planner").json() == out
    data = call("/dashboard").json()
    matches = [a for a in data["drift"] if a["run_id"] == run_id]
    assert len(matches) == 1 and matches[0]["evidence"] == out
    assert not db.execute("SELECT 1 FROM ops.proposal WHERE run_id=%s", (run_id,)).fetchone()
    monkeypatch.setenv("SCM_DASHBOARD_TOKEN", "reviewer"*24)
    monkeypatch.setattr(client, "request", lambda *args: data)
    at = AppTest.from_file("dashboard/app.py", default_timeout=30).run()
    at.get("button_group")[0].set_value("드리프트").run()
    assert not at.exception and any("개념 변화 의심" in w.value for w in at.warning)
    assert any(out["report"] == t.value for t in at.text)
    def failed(_):
        raise RuntimeError
    monkeypatch.setattr(agent, "review", failed)
    assert call(path, body, "planner").json()["source"] == "fallback"
    db.execute("""
        UPDATE mart.daily d SET closing=100+(r.day-a.day+56)%%7
        FROM ops.run a JOIN ops.run r USING(site,sku)
        WHERE a.run_id=%s AND r.run_id=d.run_id AND r.day<a.day
    """, (run_id,))
    db.execute("""
        UPDATE ops.forecast f SET p50=50
        FROM ops.run a JOIN ops.run r USING(site,sku)
        WHERE a.run_id=%s AND r.run_id=f.run_id AND r.day<a.day
    """, (run_id,))
    assert call(path, body, "planner").json()["status"] == "NORMAL"
    assert all(a["run_id"] != run_id for a in call("/dashboard").json()["drift"])
    db.execute("UPDATE ops.run SET status='BLOCKED' WHERE run_id=%s", (run_id,))
    assert call(path, body, "planner").status_code == 409
