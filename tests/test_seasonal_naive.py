import os
from datetime import datetime
from decimal import Decimal

import psycopg
import pytest

from src.forecasting.backtest import SQL, evaluate, run
from src.forecasting.seasonal_naive import pinball_loss, predict, wmape

FIRST = datetime.fromisoformat("2025-01-29T06:10+09:00")
END = datetime.fromisoformat("2025-03-02T06:10+09:00")
ROW = dict(horizon=1, history_status="COMPLETE", seasonal_qty=0,
           same_dow_mean=Decimal("8.5"), mean_7=7, mean_28=9)


def test_zero_is_a_valid_forecast():
    result = predict(ROW)
    assert (result.value, result.method) == (0, "seasonal_naive")


@pytest.mark.parametrize("bad", [None, -1, float("nan"), float("inf"), "3", True])
def test_same_weekday_fallback(bad):
    result = predict(dict(ROW, seasonal_qty=bad))
    assert (result.value, result.method) == (8.5, "same_dow_mean")


def test_fallback_order_and_hold():
    row = dict(ROW, seasonal_qty=None, same_dow_mean=None, history_status="COLD_START")
    assert predict(row).method == "mean_7"
    row["mean_7"] = -1
    assert predict(row).method == "mean_28"
    row["mean_28"] = None
    assert predict(row).reason == "no_valid_history"


@pytest.mark.parametrize("row", [None, {}, dict(ROW, history_status="NO_CLOSE"),
                         dict(ROW, history_status="bad"), dict(ROW, horizon=29)])
def test_hold(row):
    assert predict(row).value is None


def test_manual_metrics():
    actual, point = [10, 0, 20], [8, 4, 15]
    assert wmape(actual, point) == pytest.approx(11 / 30)
    assert pinball_loss(actual, point, 0.1) == pytest.approx(4.3 / 3)
    assert pinball_loss(actual, point, 0.5) == pytest.approx(5.5 / 3)
    assert pinball_loss(actual, point, 0.9) == pytest.approx(6.7 / 3)
    assert wmape([0], [12]) is None
    assert pinball_loss([0], [12], 0.9) == pytest.approx(1.2)


@pytest.mark.parametrize("a,p", [([], []), ([1], []), ([-1], [1]), ([2], [None])])
def test_invalid_metrics(a, p):
    with pytest.raises(ValueError):
        wmape(a, p)
    with pytest.raises(ValueError):
        pinball_loss(a, p, 0.5)


@pytest.mark.parametrize("alpha", [0, 1, -1, float("nan")])
def test_invalid_quantile(alpha):
    with pytest.raises(ValueError):
        pinball_loss([1], [1], alpha)


def test_audit_and_denominator():
    metrics, audit = evaluate([dict(ROW, actual=None), dict(ROW, actual=5, seasonal_qty=None),
                               dict(ROW, actual=9, history_status="NO_CLOSE")])
    assert metrics["scored"] == 1 and metrics["wmape"] == pytest.approx(0.7)
    assert [r["scored"] for r in audit] == [False, True, False]
    assert evaluate([])[0]["wmape"] is None


def test_database_failure(monkeypatch):
    def unavailable(*args, **kwargs):
        raise psycopg.OperationalError()
    monkeypatch.setattr(psycopg, "connect", unavailable)
    assert run("unused", FIRST, 5, END) == (
        {"status": "hold", "reason": "database_unavailable"}, [])


def test_invalid_cutoff():
    with pytest.raises(ValueError):
        run("unused", FIRST, 5, FIRST)


@pytest.mark.skipif(not os.getenv("PIPELINE_TEST_URL"), reason="needs lightgbm_pipeline.sql")
def test_pipeline():
    metrics, audit = run(os.environ["PIPELINE_TEST_URL"], FIRST, 5, END)
    assert metrics["scored"] == metrics["rows"] == 140
    assert metrics["methods"] == {"seasonal_naive": 140}
    assert metrics["wmape"] == pytest.approx(456 / 620)
    assert metrics["pinball"] == pytest.approx({"0.1": 268 / 140, "0.5": 228 / 140,
                                                "0.9": 188 / 140})
    for r in audit:
        age = (r["anchor_day"] - r["seasonal_day"]).days
        assert 0 <= age < 7
        assert r["seasonal_day"].weekday() == r["target_day"].weekday()
        assert r["value"] == ((r["seasonal_day"] - FIRST.date()).days + 28) % 10
    assert run(os.environ["PIPELINE_TEST_URL"], FIRST, 1, FIRST.replace(hour=7))[0]["status"] == "hold"


@pytest.mark.skipif(not os.getenv("PIPELINE_TEST_URL"), reason="needs lightgbm_pipeline.sql")
def test_weekly_and_blocked_history():
    params = {"origin": FIRST, "label_as_of": END}
    with psycopg.connect(os.environ["PIPELINE_TEST_URL"], row_factory=psycopg.rows.dict_row) as conn:
        # Shadow real tables through a rollback-only test transaction.
        with conn.transaction(force_rollback=True):
            conn.execute("""
                UPDATE mart.daily d
                SET demand=extract(isodow FROM r.day)::int,
                    gross=extract(isodow FROM r.day)::int+d.cancelled,
                    net_sales=extract(isodow FROM r.day)::int-d.returned
                FROM ops.run r WHERE r.run_id=d.run_id AND r.site=1 AND r.sku=1
                  AND r.day BETWEEN '2025-01-01' AND '2025-03-01'
            """)
            weekly, _ = evaluate(conn.execute(SQL, params))
            assert weekly["scored"] == 28 and weekly["wmape"] == 0
            assert all(loss == 0 for loss in weekly["pinball"].values())
            conn.execute("""
                INSERT INTO ops.run(site,sku,day,as_of,status)
                VALUES(1,1,'2025-01-22','2025-01-29 06:09+09','BLOCKED')
            """)
            fallback, _ = evaluate(conn.execute(SQL, params))
            assert fallback["methods"] == {"seasonal_naive": 24, "same_dow_mean": 4}
            assert fallback["wmape"] == 0
