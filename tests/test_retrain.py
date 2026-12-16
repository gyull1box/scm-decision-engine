from datetime import datetime
import json
import os
from unittest.mock import Mock

import psycopg
import pytest

from src.forecasting import compare, retrain, tracking
from src.forecasting.quantiles import QuantileModel
from test_tracking import ROW, short_store


def test_trigger():
    assert retrain.triggered({"DRIFT": 1})
    assert retrain.triggered({"APPROVE": 3, "EDIT": 1, "REJECT": 1})
    assert not retrain.triggered({"REJECT": 4})
    assert not retrain.triggered({"APPROVE": 9, "EDIT": 1})
    assert not retrain.triggered({})


@pytest.mark.parametrize("change", [{"coverage": 0.61}, {"coverage": 0.92}, {"pinball": 4},
                                    {"wmape": 0.199}, {"wmape": None}, {"wmape": float("nan")}])
def test_gate(change):
    old = dict(wmape=0.2, pinball=3, coverage=0.8)
    new = dict(wmape=0.15, pinball=2, coverage=0.79)
    assert retrain.promote(old, new)
    assert not retrain.promote(old, new | change)


def test_fallback(monkeypatch):
    assert retrain.run(None)["status"] == "HOLD"
    assert retrain.run("missing", cutoff=datetime(2024, 1, 1))["status"] == "HOLD"
    model = QuantileModel.fit([dict(ROW, sample_weight=-1)])
    assert model.reason == "invalid_weight"
    assert model.predict(ROW).method == "seasonal_naive"
    monkeypatch.setattr(tracking, "connect", Mock(side_effect=OSError()))
    assert tracking.predict_registered(ROW, "champion").method == "seasonal_naive"
    assert tracking.predict_registered({}, "champion").method == "hold"


def day(d):
    return datetime.fromisoformat(d + "T06:10+09:00")


def seed_model(dsn, store, out):
    start, first, cutoff = map(day, ("2024-01-29", "2024-02-10", "2024-03-15"))
    report, audit = compare.run(dsn, start, first, 1, cutoff, out)
    report.update(parameters=dict(start=start, first=first, cutoff=cutoff, days=1),
                  settings={"lightgbm": dict(seed=42)})
    (out / "audit.jsonl").write_text("".join(json.dumps(r, default=str)+"\n" for r in audit))
    (out / "metrics.json").write_text(json.dumps(report, default=str))
    client, exp = tracking.connect(store)
    tracking.register(client, exp, out, report, audit, "lightgbm", "seed")
    return client


@pytest.mark.skipif(not os.getenv("CQR_TEST_URL"), reason="needs isolated quantile_history.sql")
def test_registry_cycle(short_store, tmp_path, monkeypatch):
    dsn = os.environ["CQR_TEST_URL"]
    client = seed_model(dsn, short_store, tmp_path)
    cutoff = day("2024-12-31")
    def execute(**kwargs):
        return retrain.run(dsn, short_store, cutoff=cutoff, **kwargs)
    assert execute(bootstrap=1)["active"] == "1"
    assert execute(bootstrap=1)["status"] == "HOLD"
    uri = f"models:/{retrain.NAME}/1"
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute("""
          WITH cases AS (
            SELECT r.run_id,r.as_of, (ARRAY['APPROVE','EDIT','REJECT'])[i] AS action
            FROM generate_series(1,3) i CROSS JOIN ops.run r
            WHERE r.day=date '2024-10-01'+i AND site=1 AND sku=1
          ), proposals AS (
            INSERT INTO ops.proposal(run_id,version,model_uri,policy,qty_ea,report,expires_at)
            SELECT run_id,1,%s,'test',24,'{}',as_of+interval '1 day' FROM cases
            ON CONFLICT(run_id,version) DO UPDATE SET model_uri=excluded.model_uri
            RETURNING id,run_id
          )
          INSERT INTO ops.feedback(proposal_id,actor,action,final_ea,reason,decided_at)
          SELECT id,'buyer',action,CASE action WHEN 'EDIT' THEN 36 WHEN 'REJECT' THEN 0 ELSE 24 END,
                 'fixture',as_of+interval '1 hour' FROM proposals JOIN cases USING(run_id)
          ON CONFLICT DO NOTHING
        """, (uri,))
        db.execute("""
          INSERT INTO ops.alert(run_id,kind,evidence,created_at)
          SELECT run_id,%s,'{"status":"DRIFT","signals":["CONCEPT"]}',as_of
          FROM ops.run WHERE site=1 AND sku=1 AND day=date '2024-12-28'
          ON CONFLICT DO NOTHING
        """, ("DRIFT:" + uri,))
    # Crash after the alias changes, before the PostgreSQL status update.
    with monkeypatch.context() as patch:
        original = retrain.current
        def interrupted(c):
            active = original(c)
            if active == "2":
                raise OSError("lost confirmation")
            return active
        patch.setattr(retrain, "current", interrupted)
        assert execute()["status"] == "HOLD"
    result = execute()
    print("cycle", json.dumps(result))
    assert result["status"] == "PROMOTED", result
    assert result["weighted_rows"] == {"APPROVE": 28, "EDIT": 28, "REJECT": 28}
    assert result["paired"] == 406
    assert retrain.current(client) == "2"
    assert tracking.predict_registered(ROW, "champion", short_store).method == "lightgbm"
    metrics = client.get_run(result["run_id"]).data.metrics
    assert metrics["candidate_wmape"] < metrics["incumbent_wmape"]
    assert execute()["status"] == "SKIPPED"
    with psycopg.connect(dsn, autocommit=True) as db:
        rid = db.execute("SELECT run_id FROM ops.run WHERE day='2024-12-30' AND site=1 AND sku=1").fetchone()[0]
        published = execute(forecast_run=rid)
        assert published["model_uri"] == f"models:/{retrain.NAME}/2", published
        assert db.execute("SELECT count(*) FROM ops.forecast WHERE run_id=%s AND model_uri=%s",
                          (rid, published["model_uri"])).fetchone()[0] == 28
        db.execute("""
          WITH cases AS (
            SELECT run_id,as_of,(ARRAY['APPROVE','EDIT','REJECT','APPROVE','APPROVE'])[i] AS action
            FROM ops.run CROSS JOIN generate_series(1,5) i
            WHERE site=1 AND sku=1 AND day=date '2024-12-20'+i
          ), proposals AS (
            INSERT INTO ops.proposal(run_id,version,model_uri,policy,qty_ea,report,expires_at)
            SELECT run_id,1,%s,'test',24,'{}',as_of+interval '1 day' FROM cases
            ON CONFLICT(run_id,version) DO UPDATE SET model_uri=excluded.model_uri
            RETURNING id,run_id
          )
          INSERT INTO ops.feedback(proposal_id,actor,action,final_ea,reason,decided_at)
          SELECT id,'buyer',action,CASE action WHEN 'EDIT' THEN 36 WHEN 'REJECT' THEN 0 ELSE 24 END,
                 'fixture',as_of+interval '1 hour' FROM proposals JOIN cases USING(run_id)
          ON CONFLICT DO NOTHING
        """, (published["model_uri"],))
    feedback = retrain.run(dsn, short_store, cutoff=day("2025-01-01"))
    print("feedback", json.dumps(feedback))
    assert feedback["events"] == {"APPROVE": 3, "EDIT": 1, "REJECT": 1}
    assert feedback["challenger"]["wmape"] > feedback["incumbent"]["wmape"]
    assert feedback["status"] == "RETAINED" and retrain.current(client) == "2"
    assert retrain.run(dsn, short_store, cutoff=day("2025-01-01"))["status"] == "SKIPPED"
    assert execute(forecast_run=rid)["model_uri"] == published["model_uri"]
    with psycopg.connect(dsn) as db:
        earlier = db.execute("SELECT run_id FROM ops.run WHERE day='2024-12-29' AND site=1 AND sku=1").fetchone()[0]
        assert execute(forecast_run=earlier)["reason"] == "model_newer_than_origin"
        assert db.execute("SELECT count(*) FROM ops.forecast WHERE run_id=%s AND model_uri=%s",
                          (rid, published["model_uri"])).fetchone()[0] == 28
    assert execute(rollback=True)["active"] == "1"
    assert execute()["status"] == "SKIPPED"
    assert execute(rollback=True)["status"] == "HOLD"
    assert len(client.search_model_versions()) == 3
    monkeypatch.setattr(tracking, "connect", Mock(side_effect=OSError("offline")))
    assert execute()["status"] == "HOLD"
    assert retrain.current(client) == "1"
