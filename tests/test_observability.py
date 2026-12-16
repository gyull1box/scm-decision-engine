import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry, generate_latest

from src.monitoring import metrics as m


def read():
    registry = CollectorRegistry()
    registry.register(m.Business())
    return generate_latest(registry).decode()


def test_http_failure_and_privacy():
    app = FastAPI()
    app.add_middleware(m.ObserveHTTP)

    @app.get("/case/{identity}")
    def fail(identity: str):
        raise RuntimeError(identity)

    client = TestClient(app, raise_server_exceptions=False)
    error = m.REQUESTS.labels("5xx")
    before = error._value.get()
    assert client.get("/case/private-token?sku=sku-secret").status_code == 500
    assert error._value.get() == before + 1
    output = generate_latest(m.REGISTRY).decode()
    assert "private-token" not in output and "sku-secret" not in output
    assert "scm_http_duration_seconds_bucket" in output


def test_counter_failure_keeps_response(monkeypatch):
    app = FastAPI()
    app.add_middleware(m.ObserveHTTP)
    monkeypatch.setattr(m.LATENCY, "observe", lambda *_: 1 / 0)
    assert TestClient(app).get("/missing").status_code == 404


def test_missing_sources(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SCM_POLICY_FILE", str(tmp_path / "none"))
    output = read()
    assert "scm_database_up 0.0" in output and "scm_simulation_available 0.0" in output
    assert "scm_proposals{" not in output and "scm_simulation_total{" not in output


def test_database_failure_keeps_simulation(monkeypatch):
    monkeypatch.setattr(m, "snapshot", lambda: 1 / 0)
    monkeypatch.delenv("SCM_POLICY_FILE", raising=False)
    output = read()
    assert "scm_database_up 0.0" in output and "scm_evaluation_available 0.0" in output
    assert 'scm_simulation_total{policy="after"} 700264.0' in output


@pytest.mark.parametrize("bad", [None, True, -1, 1.1, float("nan"), float("inf"), "0.9"])
def test_invalid_model_is_not_a_zero(monkeypatch, bad):
    row = dict.fromkeys("pending approved edited rejected expired holds data_count concept_count held".split(), 0)
    scores = dict(coverage=bad, wmape=0.2, pinball=1)
    row.update(result=dict(incumbent=scores, challenger=scores), evaluated=1)
    monkeypatch.setattr(m, "snapshot", lambda: row)
    output = read()
    assert "scm_database_up 1.0" in output and "scm_evaluation_available 0.0" in output
    assert "scm_evaluation_wmape{" not in output


def test_worker_heartbeat(monkeypatch):
    registries = []
    monkeypatch.setattr(m, "serve", registries.append)
    record = m.worker_metrics(90)
    registry, = registries
    record(True)
    last = registry.get_sample_value("scm_worker_last_success_seconds")
    assert last > 0 and registry.get_sample_value("scm_worker_success") == 1
    record(False)
    assert registry.get_sample_value("scm_worker_last_success_seconds") == last
    assert registry.get_sample_value("scm_worker_success") == 0
    assert registry.get_sample_value("scm_worker_failures_total") == 1


def test_exporter_port_conflict(monkeypatch):
    monkeypatch.setattr(m, "start_http_server", lambda *a, **kw: 1 / 0)
    assert m.serve(m.REGISTRY) is None


@pytest.mark.skipif(not os.getenv("API_TEST_URL"), reason="PostgreSQL fixture required")
def test_postgres_snapshot(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["API_TEST_URL"])
    row = m.snapshot()
    assert row["pending"] >= 0 and row["data_count"] >= 0
    assert "scm_database_up 1.0" in read()
