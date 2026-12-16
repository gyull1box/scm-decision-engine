import os
from datetime import datetime
from unittest.mock import Mock

import psycopg
import pytest

from src.forecasting import calibrate
from src.forecasting.conformal import CalibratedModel, estimate, evaluate, fit, metrics
from src.forecasting.quantiles import Prediction

ROW = dict(site=1, sku=2, horizon=1, origin_at=0, target_day=1, history_status="PARTIAL",
           actual=5, seasonal_qty=3)
RAW = Prediction((1, 4, 6), "lightgbm", "ok")
START = datetime.fromisoformat("2024-01-29T06:10+09:00")
CAL = datetime.fromisoformat("2024-08-01T06:10+09:00")
FIRST = datetime.fromisoformat("2024-11-01T06:10+09:00")
END = datetime.fromisoformat("2024-12-31T06:10+09:00")


def stub(raw=RAW):
    return Mock(predict=Mock(return_value=raw))


def test_finite_sample_rank():
    assert estimate(list(range(28))) == 23  # ceil(29 * .8) = 24, indexed from one
    assert estimate(list(reversed(range(29)))) == 23
    assert estimate([0] * 28) == 0
    assert estimate([0] * 27) is None
    assert estimate([0] * 28 + [float("nan")]) is None


def test_stratified_fit_and_filter():
    rows = [dict(ROW, target_day=i, y_demand=8) for i in range(28)]
    rows += [dict(ROW, horizon=2, y_demand=0), dict(ROW, sku=3, y_demand=None)]
    assert fit(stub(), rows) == {"1/2/1": {"n": 28, "delta": 2},
                                 "1/2/2": {"n": 1, "delta": None}}
    assert fit(stub(Prediction((2, 2, 2), "seasonal_naive", "fallback")), rows) == {}
    with pytest.raises(ValueError):
        fit(stub(), rows + rows)


def test_lower_bound_clipped_and_median_fixed():
    model = CalibratedModel(stub(), {"1/2/1": {"n": 28, "delta": 2}})
    assert model.predict(ROW).quantiles == (0, 4, 8)
    assert model.predict(dict(ROW, site=3)).reason == "uncalibrated"


@pytest.mark.parametrize("entry", [None, {}, {"n": 27, "delta": 3},
                                    {"n": 28, "delta": -1}, {"n": 28, "delta": float("inf")}])
def test_invalid_profile_returns_raw(entry):
    result = CalibratedModel(stub(), {"1/2/1": entry}).predict(ROW)
    assert result.method == "lightgbm" and result.quantiles == RAW.quantiles


def test_missing_or_broken_artifact(tmp_path):
    (tmp_path / "profile.json").write_text("{", encoding="utf-8")
    model = CalibratedModel.load(tmp_path)
    assert model.profile == {}
    assert model.predict(ROW).method == "seasonal_naive"
    assert model.predict(None).method == "hold"
    assert CalibratedModel(stub(Prediction((9, 1, 3), "lightgbm", "bad")), {}).predict(ROW).method == "seasonal_naive"


def test_paired_only_and_metric_math():
    model = CalibratedModel(stub(), {"1/2/1": {"n": 28, "delta": 2}})
    r = dict(ROW, actual=8)
    summary, _ = evaluate(model, [r, dict(r, horizon=2), dict(r, actual=None, origin_at=1)])
    assert summary["fallback_rows"] == 1
    assert summary["before"]["paired_rows"] == summary["after"]["paired_rows"] == 1
    assert summary["before"]["interval_coverage"] == 0
    assert summary["after"]["interval_coverage"] == 1
    assert summary["before"]["mean_width"] == 5
    assert summary["after"]["mean_width"] == 8
    assert summary["before"]["pinball_p90"] == pytest.approx(1.8)
    assert summary["after"]["pinball_p90"] == 0
    assert summary["before"]["pinball_p50"] == summary["after"]["pinball_p50"] == 2
    assert evaluate(model, [dict(r, horizon=2)])[0]["status"] == "hold"
    assert metrics([], "before") is None
    with pytest.raises(ValueError):
        evaluate(model, [r, r])


def test_date_leakage():
    calibrate.guard([ROW], [dict(ROW, target_day=2)], 1)
    with pytest.raises(ValueError):
        calibrate.guard([ROW], [ROW], 1)
    with pytest.raises(ValueError):
        calibrate.guard([ROW], [], 0)


def test_invalid_dates_and_outage(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        calibrate.run("", START, CAL, CAL, 28, END, tmp_path)
    monkeypatch.setattr(psycopg, "connect", Mock(side_effect=psycopg.OperationalError()))
    assert calibrate.run("", START, CAL, FIRST, 28, END, tmp_path)["status"] == "hold"
    assert calibrate.publish(tmp_path)["status"] == "pending"


def test_tracking_outage(monkeypatch, tmp_path):
    for name in ["audit.jsonl", "horizons.json", "profile.json", "p10.txt", "p50.txt", "p90.txt"]:
        (tmp_path / name).write_text("keep", encoding="utf-8")
    calibrate.write(tmp_path / "metrics.json", {"status": "ok"})
    monkeypatch.setattr(calibrate, "connect", Mock(side_effect=OSError("offline")))
    state = calibrate.publish(tmp_path)
    assert state["status"] == "pending" and state["error"] == "OSError"
    assert (tmp_path / "profile.json").read_text() == "keep"


@pytest.mark.skipif(not os.getenv("CQR_TEST_URL"), reason="requires quantile_history.sql")
def test_full_split(tmp_path):
    result = calibrate.run(os.environ["CQR_TEST_URL"], START, CAL, FIRST, 28, END, tmp_path)
    assert result["status"] == "ok" and result["fallback_rows"] == 0
    assert result["before"]["paired_rows"] == result["after"]["paired_rows"] == 784
    assert result["before"]["pinball_p50"] == result["after"]["pinball_p50"]
    assert result["after"]["interval_coverage"] >= result["before"]["interval_coverage"]
    model = CalibratedModel.load(tmp_path)
    assert len(model.profile) == 28
    assert model.profile["1/1/1"]["n"] == 92 and model.profile["1/1/28"]["n"] == 65
