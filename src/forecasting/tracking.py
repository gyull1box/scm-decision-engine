"""Publish an existing local comparison. Retry without training or changing the split."""
import argparse
import hashlib
import json
import os
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from .compare import scores
from .quantiles import FEATURES, LEVELS, Prediction, fallback
from .seasonal_naive import valid

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STORE = ROOT / ".local" / "mlflow"
NAMES = {"seasonal_naive": "StockPulse-SeasonalNaive", "lightgbm": "StockPulse-LightGBM"}
POINTS = ["p10", "p50", "p90"]


def summarize(rows, kind):
    pairs = [r for r in rows if r["paired"]]
    key = "baseline" if kind == "seasonal_naive" else "quantiles"
    if not pairs or any(not valid(r["actual"]) or r["method"] != "lightgbm"
                        or not all(valid(v) for v in r[key]) for r in pairs):
        raise ValueError("No valid paired evaluation")
    result = scores(pairs, key)
    metrics = {"paired_rows": len(pairs), "evaluation_rows": len(rows),
               "prediction_coverage": sum(r[key] is not None and valid(r[key][1])
                                          for r in rows) / len(rows)}
    if result["wmape"] is not None:
        metrics["wmape"] = result["wmape"]
    for q, name in zip(LEVELS, POINTS):
        metrics["pinball_" + name] = result["pinball"][str(q)]
    coverage = sum(r[key][0] <= r["actual"] <= r[key][2] for r in pairs) / len(pairs)
    if kind == "seasonal_naive":
        metrics["point_hit_rate"] = coverage
        metrics["fallback_rows"] = sum(r["baseline_method"] != kind for r in rows)
    else:
        metrics["interval_coverage"] = coverage
        metrics["crossings"] = sum(r["crossed"] for r in rows)
        metrics["fallback_rows"] = sum(r["method"] != kind for r in rows)
    return metrics


def connect(store):
    os.environ.setdefault("MLFLOW_ENABLE_ARTIFACTS_PROGRESS_BAR", "false")
    os.environ.setdefault("MLFLOW_ENABLE_TELEMETRY", "false")
    import mlflow
    remote = os.getenv("SCM_MLFLOW_URI")
    if not remote:
        store.mkdir(parents=True, exist_ok=True)
    uri = remote or "sqlite:///" + (store / "mlflow.db").resolve().as_posix()
    mlflow.set_tracking_uri(uri)
    mlflow.set_registry_uri(uri)
    client = mlflow.MlflowClient()
    experiment = client.get_experiment_by_name("StockPulse")
    if experiment:
        return client, experiment.experiment_id
    location = None if remote else (store / "artifacts").as_uri()
    return client, client.create_experiment("StockPulse", artifact_location=location)


def predict_registered(row, model_version, store=DEFAULT_STORE):
    """Use a previously verified local version. Do not guess the latest version."""
    try:
        client, _ = connect(Path(store).resolve())
        import mlflow
        import pandas as pd
        name = NAMES["lightgbm"]
        item = (client.get_model_version_by_alias(name, "champion") if model_version == "champion"
                else client.get_model_version(name, str(model_version)))
        if item.tags.get("validation") != "verified":
            return fallback(row, "unverified_version")
        model = mlflow.pyfunc.load_model(f"models:/{name}/{item.version}")
        result = model.predict(pd.DataFrame([row or {}])).iloc[0]
        if result["method"] != "lightgbm":
            return fallback(row, result["reason"].split("/")[0])
        values = tuple(float(result[k]) for k in POINTS)
        if not all(valid(x) for x in values) or list(values) != sorted(values):
            return fallback(row, "invalid_registry_output")
        return Prediction(values, "lightgbm", result["reason"], result["reason"] == "reordered")
    except Exception as exc:
        return fallback(row, f"registry_failure:{type(exc).__name__}")


def package(path, out, kind):
    import mlflow
    from .serving import StockPulseModel
    artifacts = {name: str(out / (name + ".txt")) for name in POINTS} if kind == "lightgbm" else {}
    packages = ["mlflow", "numpy", "pandas", "cloudpickle"]
    if artifacts:
        packages.append("lightgbm")
    mlflow.pyfunc.save_model(
        path=str(path), python_model=StockPulseModel(kind), artifacts=artifacts,
        code_paths=[str(ROOT / "src")],
        pip_requirements=[f"{p}=={version(p)}" for p in packages],
    )


def verify(uri, rows, kind):
    import mlflow
    import numpy as np
    import pandas as pd
    loaded = mlflow.pyfunc.load_model(uri)
    keys = (*FEATURES, "seasonal_qty", "history_status")
    data = [{k: r[k] for k in keys} for r in rows]
    frame = pd.DataFrame(data)
    for k in ("promo_discount", "mean_7", "mean_28", "std_28", "same_dow_mean"):
        frame[k] = pd.to_numeric(frame[k])
    actual = loaded.predict(frame)
    key = "baseline" if kind == "seasonal_naive" else "quantiles"
    expected = np.asarray([r[key] or [None] * 3 for r in rows], dtype=float)
    methods = [r["baseline_method" if key == "baseline" else "method"] for r in rows]
    if actual.method.tolist() != methods or not np.allclose(
            actual[POINTS].to_numpy(dtype=float), expected, atol=1e-9, rtol=1e-9, equal_nan=True):
        raise ValueError("Artifact predictions differ from audit")


def register(client, experiment, out, report, rows, kind, batch):
    from mlflow.entities import Metric, Param
    import time

    name = NAMES[kind]
    # One version per model and export, even when the second publication failed.
    versions = client.search_model_versions(f"name='{name}'")
    for item in versions:
        if item.tags.get("batch") == batch:
            uri = f"models:/{name}/{item.version}"
            verify(uri, rows, kind)
            client.set_model_version_tag(name, item.version, "validation", "verified")
            client.set_terminated(item.run_id, "FINISHED")
            return {"run_id": item.run_id, "uri": uri, "verified_rows": len(rows)}

    run = client.create_run(experiment, run_name=kind, tags={"batch": batch, "model": kind})
    rid = run.info.run_id
    try:
        metrics = summarize(rows, kind)
        params = {k: report["parameters"][k] for k in ("start", "first", "days", "cutoff")}
        params.update(report["settings"][kind], horizon=28, training_rows=(
            report["training_rows"] if kind == "lightgbm" else 0))
        now = int(time.time() * 1000)
        client.log_batch(rid, metrics=[Metric(k, v, now, 0) for k, v in metrics.items()],
                         params=[Param(k, str(v)) for k, v in params.items()])
        for file in ("metrics.json", "audit.jsonl"):
            client.log_artifact(rid, str(out / file), artifact_path="evaluation")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "model"
            package(path, out, kind)
            verify(str(path), rows, kind)
            client.log_artifacts(rid, str(path), artifact_path="model")
        if not client.search_registered_models(filter_string=f"name='{name}'"):
            client.create_registered_model(name)
        item = client.create_model_version(
            name, run.info.artifact_uri.rstrip("/") + "/model", run_id=rid,
            tags={"batch": batch, "validation": "pending"})
        uri = f"models:/{name}/{item.version}"
        verify(uri, rows, kind)
        client.set_model_version_tag(name, item.version, "validation", "verified")
        client.set_terminated(rid, "FINISHED")
        return {"run_id": rid, "uri": uri, "verified_rows": len(rows)}
    except Exception:
        client.set_terminated(rid, "FAILED")
        raise


def publish(out, store=DEFAULT_STORE):
    out, store = Path(out).resolve(), Path(store).resolve()
    result = {"status": "pending", "models": {}}
    try:
        report = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
        audit = (out / "audit.jsonl").read_bytes()
        rows = [json.loads(line) for line in audit.splitlines()]
        if report["status"] != "ok" or not report.get("paired") or len(rows) != report["rows"]:
            raise ValueError("Incomplete comparison")
        digest = hashlib.sha256(audit)
        digest.update((out / "metrics.json").read_bytes())
        for name in POINTS:
            digest.update((out / (name + ".txt")).read_bytes())
        result["batch"] = digest.hexdigest()
        client, experiment = connect(store)
        for kind in NAMES:
            result["models"][kind] = register(client, experiment, out, report, rows,
                                               kind, result["batch"])
        result["status"] = "verified"
    except Exception as exc:
        # The local export remains the retry source. Never discard forecasts on an outage.
        result["error"] = type(exc).__name__
        result["detail"] = str(exc)[:300]
    if out.is_dir():
        (out / "tracking.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE)
    args = parser.parse_args()
    state = publish(args.out, args.store)
    print(json.dumps(state, indent=2))
    if state["status"] != "verified":
        raise SystemExit(3)
