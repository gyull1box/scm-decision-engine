"""Read-only acceptance tests against the running demo. Run via stockpulse.sh test."""
import json
import os

import httpx
import psycopg
import pytest


@pytest.fixture(scope="module")
def api():
    users = json.loads(os.environ["SCM_API_USERS"])
    token = next(t for t, user in users.items() if user["role"] == "approver")
    with httpx.Client(base_url="http://api:8000", headers={"Authorization": "Bearer " + token},
                      timeout=30, trust_env=False) as client:
        yield client


def test_endpoints(api):
    assert api.get("/health/ready").json() == {"status": "ready"}
    assert api.get("http://dashboard:8501/_stcore/health", headers={"Authorization": ""}).text == "ok"
    assert api.get("http://mlflow:5000/health", headers={"Authorization": ""}).is_success
    assert api.get("/dashboard", headers={"Authorization": ""}).status_code == 401
    assert api.get("/dashboard/policies").json()["source"] == "simulation"


def test_copilot_and_drift(api):
    data = api.get("/dashboard").raise_for_status().json()
    assert len(data["forecast"]) == 11
    assert len(data["history"]) == 14
    assert len(data["alerts"]) == 4
    assert len(data["drift"]) == 3
    assert all(a["evidence"]["source"] == "langgraph" for a in data["drift"])
    assert {tuple(a["evidence"]["signals"]) for a in data["drift"]} == {
        ("DATA",), ("CONCEPT",), ("DATA", "CONCEPT")}
    case = api.get("/copilot/" + data["context"]["thread_id"]).raise_for_status().json()
    assert case["reports"]["executive"]
    assert case["proposal"]["id"] == data["proposal"]["id"]


def test_registry_matches_database():
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        job = db.execute("""SELECT status,champion,candidate,result FROM ops.retrain_job
                            ORDER BY changed_at DESC LIMIT 1""").fetchone()
        assert job and job[0] in ("PROMOTED", "RETAINED", "ROLLED_BACK")
        assert db.execute("SELECT count(*) FROM ops.proposal").fetchone()[0] == 4
        assert job[3]["paired"] == 406 * 4
    with httpx.Client(base_url="http://mlflow:5000/api/2.0/mlflow/", timeout=15) as client:
        model = client.get("registered-models/get", params={"name": "StockPulse-LightGBM"})
        aliases = model.raise_for_status().json()["registered_model"]["aliases"]
        active = next(str(row["version"]) for row in aliases if row["alias"] == "champion")
        assert active == (job[2] if job[0] == "PROMOTED" else job[1])
        run = client.get("runs/get", params={"run_id": job[3]["run_id"]}).raise_for_status().json()
        names = {r["key"] for r in run["run"]["data"]["metrics"]}
        assert {"candidate_wmape", "incumbent_wmape", "candidate_coverage"} <= names
