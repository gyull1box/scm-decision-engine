"""Generate review cases via FastAPI for tests/dashboard_demo.sql."""
import os
from uuid import uuid4

import httpx
import psycopg


def seed():
    headers = {"Authorization": "Bearer " + os.environ["SCM_DEMO_PLANNER"]}
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        ids = db.execute("""SELECT DISTINCT run_id FROM ops.forecast WHERE model_uri='CQR-v1'
                            ORDER BY run_id""").fetchall()
    if len(ids) != 4:
        raise ValueError("Expected four dashboard demo runs")
    with httpx.Client(base_url=os.environ["SCM_API_URL"], timeout=60, trust_env=False) as client:
        for (run_id,) in ids:
            result = client.post("/copilot", json=dict(run_id=run_id, model_uri="CQR-v1"),
                                 headers={**headers, "Idempotency-Key": str(uuid4())})
            result.raise_for_status()
            assert result.json()["status"] == "WAITING"


if __name__ == "__main__":
    seed()
