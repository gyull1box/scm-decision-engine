"""Run with python -m uvicorn src.api.main:app --host 127.0.0.1."""
from contextlib import asynccontextmanager, contextmanager
import json
import os
from secrets import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import psycopg
from psycopg.rows import dict_row

from . import approval
from src.monitoring import metrics

Key = Annotated[UUID, Header(alias="Idempotency-Key")]
ProposalId = Annotated[int, Path(gt=0, le=approval.MAX_ID)]
Version = Annotated[str, Header(alias="If-Match", pattern=r'^"[1-9][0-9]{0,9}"$')]
bearer = HTTPBearer(auto_error=False)


def principal(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    try:
        users = json.loads(os.environ.get("SCM_API_USERS", "{}"))
        if not isinstance(users, dict) or not users:
            raise ValueError
        for token, user in users.items():
            if (len(token) < 24 or not isinstance(user, dict)
                    or user.get("role") not in ("planner", "approver")
                    or not isinstance(user.get("actor"), str) or not user["actor"].strip()):
                raise ValueError
        for token, user in users.items():
            if credentials and compare_digest(credentials.credentials.encode(), token.encode()):
                return user
    except ValueError:
        raise HTTPException(503, "auth_unavailable") from None
    raise HTTPException(401, "invalid_credentials", headers={"WWW-Authenticate": "Bearer"})


def require(role):
    def check(user=Depends(principal)):
        if user["role"] != role:
            raise HTTPException(403, "role_forbidden")
        return user["actor"]
    return check


@contextmanager
def transaction():
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise HTTPException(503, "database_unavailable")
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=3) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            db.execute("SET LOCAL lock_timeout='5s'")
            db.execute("SET LOCAL statement_timeout='10s'")
            yield db
    except psycopg.errors.UniqueViolation:
        raise HTTPException(409, "duplicate_write") from None
    except (psycopg.Error, ValueError):
        raise HTTPException(503, "database_unavailable", headers={"Retry-After": "3"}) from None


@asynccontextmanager
async def lifespan(app):
    server = metrics.serve(metrics.REGISTRY) if os.getenv("SCM_METRICS") == "1" else None
    try:
        yield
    finally:
        if server:
            server[0].shutdown()
            server[0].server_close()


app = FastAPI(title="StockPulse Approval API", version="1.0", lifespan=lifespan)
app.add_middleware(metrics.ObserveHTTP)


@app.get("/health/ready")
def ready():
    with transaction() as db:
        db.execute("SELECT 1 FROM ops.proposal_history LIMIT 1")
        db.execute("SELECT 1 FROM ops.copilot_case LIMIT 1")
        db.execute("SELECT 1 FROM checkpoints LIMIT 1")
    return {"status": "ready"}


@app.post("/monitor/drift", dependencies=[Depends(require("planner"))])
def check_drift(body: approval.Create):
    from src.monitoring.drift import monitor
    return monitor(body.run_id, body.model_uri)


@app.get("/dashboard")
def dashboard(proposal_id: Annotated[int | None, Query(gt=0, le=approval.MAX_ID)] = None,
              user=Depends(principal)):
    from .overview import overview
    with transaction() as db:
        return overview(db, proposal_id, user)


@app.get("/dashboard/policies", dependencies=[Depends(principal)])
def policies():
    from .overview import policy_snapshot
    return policy_snapshot()


@app.post("/proposals", status_code=201)
def propose(body: approval.Create, key: Key, actor: str = Depends(require("planner"))):
    with transaction() as db:
        return approval.create(db, body, actor, key)


@app.get("/proposals", dependencies=[Depends(principal)])
def history(run_id: Annotated[int | None, Query(gt=0, le=approval.MAX_ID)] = None,
            limit: Annotated[int, Query(ge=1, le=100)] = 50,
            before_id: Annotated[int | None, Query(gt=0, le=approval.MAX_ID)] = None):
    with transaction() as db:
        return db.execute("""
            SELECT * FROM ops.proposal_history
            WHERE (%s::bigint IS NULL OR run_id=%s) AND (%s::bigint IS NULL OR id<%s)
            ORDER BY id DESC LIMIT %s
            """, (run_id, run_id, before_id, before_id, limit)).fetchall()


@app.get("/proposals/{pid}", dependencies=[Depends(principal)])
def get_proposal(pid: ProposalId):
    with transaction() as db:
        return approval.detail(db, pid)


@app.post("/proposals/{pid}/decision")
def decision(pid: ProposalId, body: approval.Decision, key: Key, version: Version,
             actor: str = Depends(require("approver"))):
    with transaction() as db:
        saved = approval.decide(db, pid, body, actor, key, int(version[1:-1]))
    # The decision and PO outbox have committed. A checkpoint failure must not undo them.
    try:
        with transaction() as db:
            if not db.execute("SELECT to_regclass('ops.copilot_case') AS t").fetchone()["t"]:
                return saved
            case = db.execute("SELECT thread_id FROM ops.copilot_case WHERE proposal_id=%s",
                              (pid,)).fetchone()
        if case:
            from src.agent.workflow import execute
            state = execute(case["thread_id"], resume=True)
            saved["copilot"] = {"thread_id": case["thread_id"], "status": state["status"]}
    except Exception:
        saved["copilot"] = {"status": "RESUME_PENDING"}
    return saved


@app.post("/copilot")
def start_copilot(body: approval.Create, key: Key, actor: str = Depends(require("planner"))):
    from src.agent.workflow import execute
    return execute(key, create=body, actor=actor)


@app.get("/copilot/{thread_id}", dependencies=[Depends(principal)])
def copilot_status(thread_id: UUID):
    from src.agent.workflow import execute
    return execute(thread_id)


@app.post("/copilot/{thread_id}/resume", dependencies=[Depends(principal)])
def resume_copilot(thread_id: UUID):
    from src.agent.workflow import execute
    return execute(thread_id, resume=True)
