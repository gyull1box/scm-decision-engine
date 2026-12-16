import os
from datetime import datetime
from unittest.mock import Mock

import lightgbm
import pytest

from src.forecasting.compare import compare, run
from src.forecasting.quantiles import QuantileModel, vector

ROW = dict(site=1, sku=2, horizon=1, target_dow=3, target_month=6, weekend=0,
           promo_discount=0.2, lag_1=8, lag_7=7, lag_28=5, mean_7=8, mean_28=7,
           std_28=2, same_dow_mean=6, valid_7=7, valid_28=28, censored_28=0,
           missing_28=0, history_status="COMPLETE", seasonal_qty=7, origin_at="A",
           y_demand=9, actual=10)


def stub(*values):
    boosters = []
    for value in values:
        booster = Mock()
        booster.predict.return_value = [value]
        boosters.append(booster)
    return QuantileModel(boosters, "ready")


def test_label_isolation():
    assert vector(ROW) == vector(dict(ROW, actual=999, y_demand=555, label_run_id=4))


def test_crossing_repaired_and_audited():
    result = stub(8, 3, 5).predict(ROW)
    assert result.quantiles == (3, 5, 8) and result.crossed


@pytest.mark.parametrize("change", [
    {"valid_28": 4}, {"target_month": 13}, {"promo_discount": 1.1},
    {"history_status": "COLD_START"}, {"std_28": None}, {"mean_28": -1},
    {"mean_28": float("inf")}, {"missing_28": 2},
])
def test_bad_input_uses_baseline(change):
    result = stub(1, 2, 3).predict(dict(ROW, **change))
    assert result.method == "seasonal_naive" and result.quantiles == (7, 7, 7)


@pytest.mark.parametrize("bad", [None, {}, dict(ROW, history_status="NO_CLOSE")])
def test_hold(bad):
    result = QuantileModel().predict(bad)
    assert result.method == "hold" and result.quantiles is None


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -2])
def test_bad_output_uses_baseline(value):
    assert stub(1, 2, value).predict(ROW).method == "seasonal_naive"


def test_failed_booster_uses_secondary_baseline():
    model = stub(2, 4, 6)
    model.boosters[1].predict.side_effect = RuntimeError("inference")
    result = model.predict(dict(ROW, seasonal_qty=None))
    assert result.method == "same_dow_mean" and result.quantiles == (6, 6, 6)


def test_training_failure(monkeypatch):
    monkeypatch.setattr(lightgbm, "train", Mock(side_effect=RuntimeError("fit")))
    model = QuantileModel.fit([ROW] * 40)
    assert model.reason.startswith("training_failed")
    assert model.predict(ROW).method == "seasonal_naive"


def test_empty_training_does_not_inflate_scores():
    result, audit = compare(QuantileModel.fit([]), [ROW])
    assert result["paired"] == 0 and result["lightgbm"] is None
    assert audit[0]["method"] == "seasonal_naive"


def test_hand_calculation_and_pair_filter():
    stats, _ = compare(stub(2, 6, 12), [ROW, dict(ROW, horizon=2, actual=None),
                                       dict(ROW, horizon=3, promo_discount=-1)])
    assert stats["paired"] == 1
    assert stats["seasonal_naive"]["wmape"] == pytest.approx(0.3)
    assert stats["lightgbm"]["wmape"] == pytest.approx(0.4)
    assert stats["lightgbm"]["pinball"] == pytest.approx({"0.1": 0.8, "0.5": 2, "0.9": 0.2})
    with pytest.raises(ValueError):
        compare(stub(2, 6, 12), [ROW, ROW])


def test_native_training(tmp_path):
    rows = [dict(ROW, lag_1=i % 12, y_demand=i % 12) for i in range(100)]
    model = QuantileModel.fit(rows)
    result = model.predict(ROW)
    assert result.method == "lightgbm"
    low, mid, high = result.quantiles
    assert 0 <= low <= mid <= high
    assert QuantileModel.load(tmp_path).predict(ROW).method == "seasonal_naive"
    for level, booster in zip((10, 50, 90), model.boosters):
        booster.save_model(str(tmp_path / f"p{level}.txt"))
    assert QuantileModel.load(tmp_path).predict(ROW) == result


@pytest.mark.skipif(not os.getenv("PIPELINE_TEST_URL"), reason="needs lightgbm_pipeline.sql")
def test_same_keys_and_cutoff():
    start, first, cutoff = [datetime.fromisoformat(s + "T06:10+09:00")
                            for s in ("2025-01-08", "2025-01-29", "2025-03-02")]
    stats, audit = run(os.environ["PIPELINE_TEST_URL"], start, first, 5, cutoff)
    assert stats["paired"] == len(audit) == 140
    assert stats["training_rows"] == 231
    assert stats["seasonal_naive"]["wmape"] == pytest.approx(456 / 620)
    assert all(row["method"] == "lightgbm" for row in audit)
