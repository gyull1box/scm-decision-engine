import pytest
from src import runtime
from src.api.main import app
from fastapi.testclient import TestClient


def test_readiness_without_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert TestClient(app).get("/health/ready").status_code == 503


@pytest.mark.parametrize("failure", ["HOLD", "exception"])
def test_worker_recovers_without_stale_heartbeat(monkeypatch, tmp_path, failure):
    marker = tmp_path / "heartbeat"
    marker.touch()
    monkeypatch.setattr(runtime, "HEARTBEAT", marker)
    outcomes = iter([failure, "SKIPPED"])
    def tick(role):
        value = next(outcomes)
        if value == "exception":
            raise ConnectionError
        return {"status": value}
    calls = []
    def sleep(seconds):
        calls.append((seconds, marker.exists()))
        if len(calls) == 2:
            raise SystemExit
    monkeypatch.setattr(runtime, "tick", tick)
    monkeypatch.setattr(runtime.time, "sleep", sleep)
    with pytest.raises(SystemExit):
        runtime.worker("retrain", 300)
    assert calls == [(30, False), (300, True)]


def test_no_demo(monkeypatch):
    monkeypatch.setenv("SCM_DEMO", "0")
    assert runtime.seed() is None
