import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

import pytest

from src.forecasting import tracking
from src.forecasting.compare import compare
from src.forecasting.quantiles import QuantileModel

ROW = dict(site=1, sku=1, horizon=1, target_dow=1, target_month=1, weekend=0,
           promo_discount=0, lag_1=3, lag_7=2, lag_28=5, mean_7=6, mean_28=6,
           std_28=2, same_dow_mean=5, valid_7=7, valid_28=28, censored_28=0,
           missing_28=0, history_status="COMPLETE", seasonal_qty=2, origin_at="A",
           y_demand=4, actual=4)


def test_coverage_contract():
    rows = [dict(actual=4, paired=True, baseline=[2]*3, baseline_method="seasonal_naive",
                 quantiles=[1, 3, 5], crossed=False, method="lightgbm"),
            dict(actual=0, paired=True, baseline=[0]*3, baseline_method="seasonal_naive",
                 quantiles=[1, 2, 3], crossed=True, method="lightgbm"),
            dict(paired=False, method="hold", baseline_method="hold",
                 crossed=False, quantiles=None, baseline=[None]*3)]
    base = tracking.summarize(rows, "seasonal_naive")
    model = tracking.summarize(rows, "lightgbm")
    assert base["point_hit_rate"] == model["interval_coverage"] == 0.5
    assert base["prediction_coverage"] == model["prediction_coverage"] == 2/3
    assert model["wmape"] == 0.75 and model["crossings"] == 1
    assert model["pinball_p50"] == 0.75
    assert "interval_coverage" not in base
    assert "wmape" not in tracking.summarize(rows[1:], "lightgbm")


def test_no_eligible_rows():
    with pytest.raises(ValueError):
        tracking.summarize([], "lightgbm")


def test_no_export(tmp_path):
    assert tracking.publish(tmp_path)["status"] == "pending"


def test_registry_unavailable(monkeypatch):
    monkeypatch.setattr(tracking, "connect", Mock(side_effect=OSError("offline")))
    result = tracking.predict_registered(ROW, 1)
    assert result.method == "seasonal_naive" and result.quantiles == (2, 2, 2)
    assert tracking.predict_registered({}, 1).method == "hold"


def test_unverified_model(monkeypatch):
    client = Mock()
    client.get_model_version.return_value.tags = {"validation": "pending"}
    monkeypatch.setattr(tracking, "connect", lambda _: (client, "1"))
    assert tracking.predict_registered(ROW, 1).reason.startswith("unverified_version")


def export(out):
    out.mkdir()
    model = QuantileModel.fit([dict(ROW, y_demand=i % 11, lag_1=i % 11) for i in range(80)])
    metrics, audit = compare(model, [ROW])
    for point, booster in zip(tracking.POINTS, model.boosters, strict=True):
        booster.save_model(str(out / (point + ".txt")))
    metrics.update(parameters=dict(start="A", first="B", days=1, cutoff="C"),
                   settings=dict(seasonal_naive={"period_days": 7}, lightgbm={"seed": 42}))
    (out / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    (out / "audit.jsonl").write_text(json.dumps(audit[0]), encoding="utf-8")
    return model.predict(ROW)


def test_publication_outage_preserves_files(tmp_path, monkeypatch):
    out = tmp_path / "out"
    export(out)
    before = {p: p.read_bytes() for p in out.iterdir()}
    monkeypatch.setattr(tracking, "connect", Mock(side_effect=OSError("offline")))
    result = tracking.publish(out, tmp_path / "store")
    assert result["status"] == "pending" and result["error"] == "OSError"
    assert json.loads((out / "tracking.json").read_text()) == result
    assert all(path.read_bytes() == content for path, content in before.items())


@pytest.fixture
def short_store():
    # MLflow nests artifacts below run IDs. Long Windows TEMP paths can exceed MAX_PATH.
    root = tracking.ROOT / ".local"
    root.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=root, ignore_cleanup_errors=True) as tmp:
        yield Path(tmp)


def test_local_registry_and_partial_retry(tmp_path, monkeypatch, short_store):
    out, store = tmp_path / "out", short_store
    expected = export(out)
    register = tracking.register

    def interrupt(*args):
        if args[-2] == "lightgbm":
            raise ConnectionError("interrupted")
        return register(*args)

    with monkeypatch.context() as patch:
        patch.setattr(tracking, "register", interrupt)
        partial = tracking.publish(out, store)
    assert partial["status"] == "pending" and "seasonal_naive" in partial["models"], partial
    result = tracking.publish(out, store)
    assert result["status"] == "verified", result
    assert result["models"]["seasonal_naive"] == partial["models"]["seasonal_naive"]
    client, exp = tracking.connect(store)
    assert len(client.search_runs([exp])) == len(client.search_model_versions()) == 2
    for kind, entry in result["models"].items():
        run = client.get_run(entry["run_id"])
        assert run.info.status == "FINISHED"
        assert run.data.params["days"] == "1"
        assert "wmape" in run.data.metrics and "pinball_p90" in run.data.metrics
        assert entry["uri"] == f"models:/{tracking.NAMES[kind]}/1"
    assert tracking.predict_registered(ROW, 1, store) == expected
    assert tracking.predict_registered(ROW, 999, store).method == "seasonal_naive"
