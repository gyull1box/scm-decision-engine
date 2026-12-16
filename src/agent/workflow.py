"""Durable LangGraph workflow, resumed only from committed PostgreSQL decisions."""
import argparse
import os
from pathlib import Path
from typing import TypedDict
from uuid import UUID, uuid5

import psycopg
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from src.api import approval
from src.api.main import transaction
from .analysis import reports, scenarios, signal

QUERY = (Path(__file__).resolve().parents[2] / "sql/10_surge.sql").read_text(encoding="utf-8")


class State(TypedDict, total=False):
    thread_id: str
    actor: str
    request: dict
    status: str
    evidence: dict
    proposal: dict
    simulation: dict
    reports: dict
    decision: dict


def detect(state):
    rid = state["request"]["run_id"]
    with transaction() as db:
        approval.lock_route(db, rid)
        approval.snapshot(db, rid)
        evidence = jsonable_encoder(db.execute(QUERY, {"run": rid}).fetchone())
        status = signal(evidence)
        if status == "SURGE":
            db.execute("""INSERT INTO ops.alert(run_id,kind,evidence)
                          VALUES(%s,'DEMAND_SURGE',%s) ON CONFLICT(run_id,kind) DO NOTHING""",
                       (rid, Jsonb(evidence)))
    return {"evidence": evidence, "status": status}


def plan(state):
    key = UUID(state["thread_id"])
    request = approval.Create(**state["request"])
    with transaction() as db:
        proposal = approval.create(db, request, state["actor"], uuid5(key, "proposal"))
        db.execute("UPDATE ops.copilot_case SET proposal_id=%s WHERE thread_id=%s",
                   (proposal["id"], key))
    return {"proposal": jsonable_encoder(proposal)}


def review(state):
    p = state["proposal"]
    # No side effects before interrupt. The resume payload never contains a user decision.
    interrupt({"proposal_id": p["id"], "version": p["version"], "reports": state["reports"]})
    with transaction() as db:
        saved = approval.detail(db, p["id"])
    if saved["state"] == "PENDING":
        raise HTTPException(409, "decision_required")
    decision = {k: saved[k] for k in ("action", "actor", "reason", "final_ea", "decided_at")}
    return {"proposal": jsonable_encoder(saved), "decision": jsonable_encoder(decision),
            "status": saved["state"]}


def build(saver):
    graph = StateGraph(State)
    graph.add_node("detect", detect)
    graph.add_node("analyze_inventory", plan)
    graph.add_node("simulate", lambda s: {"simulation": scenarios(s["proposal"])})
    graph.add_node("report", lambda s: {
        "reports": reports(s), "status": "WAITING" if s["simulation"] else s["proposal"]["state"]})
    graph.add_node("approval", review)
    graph.add_edge(START, "detect")
    graph.add_conditional_edges("detect", lambda s: "analyze_inventory" if s["status"] == "SURGE" else END)
    graph.add_edge("analyze_inventory", "simulate")
    graph.add_edge("simulate", "report")
    graph.add_conditional_edges("report", lambda s: "approval" if s["status"] == "WAITING" else END)
    graph.add_edge("approval", END)
    return graph.compile(checkpointer=saver)


def connection():
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise HTTPException(503, "database_unavailable")
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=3,
                           prepare_threshold=0)


def setup():
    with connection() as conn:
        PostgresSaver(conn).setup()


def execute(key, *, create=None, actor=None, resume=False):
    try:
        with connection() as conn:
            # Session lock is released on connection close, including failure paths.
            locked = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS ok",
                                  ("copilot/" + str(key),)).fetchone()
            if not locked["ok"]:
                raise HTTPException(409, "workflow_busy")
            case = conn.execute("SELECT * FROM ops.copilot_case WHERE thread_id=%s", (key,)).fetchone()
            if create is not None:
                body = create.model_dump()
                if case and (case["actor"] != actor or case["request_body"] != body):
                    raise HTTPException(409, "idempotency_conflict")
                if not case:
                    with transaction() as db:
                        approval.lock_route(db, create.run_id)
                        approval.snapshot(db, create.run_id)
                        case = db.execute("""INSERT INTO ops.copilot_case(thread_id,run_id,actor,request_body)
                                             VALUES(%s,%s,%s,%s) RETURNING *""",
                                          (key, create.run_id, actor, Jsonb(body))).fetchone()
            if not case:
                raise HTTPException(404, "case_not_found")
            config = {"configurable": {"thread_id": str(key)}}
            graph = build(PostgresSaver(conn))
            snap = graph.get_state(config)
            if not snap.values:
                if create is None:
                    raise HTTPException(409, "retry_original_start")
                graph.invoke({"thread_id": str(key), "request": case["request_body"],
                              "actor": case["actor"]}, config, durability="sync")
            elif snap.next and (resume or create is not None):
                if snap.interrupts:
                    if not resume:
                        return snap.values
                    with transaction() as db:
                        saved = approval.detail(db, case["proposal_id"])
                    if saved["state"] == "PENDING":
                        raise HTTPException(409, "decision_required")
                    graph.invoke(Command(resume=True), config, durability="sync")
                else:
                    graph.invoke(None, config, durability="sync")
            return graph.get_state(config).values
    except HTTPException:
        raise
    except (psycopg.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(503, "checkpoint_unavailable") from exc


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--setup", action="store_true", required=True)
    parser.parse_args()
    setup()
