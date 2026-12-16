"""Read-only LangGraph branch for monitoring. Never creates or supersedes proposals."""
from typing import TypedDict
from langgraph.graph import END, START, StateGraph


class Review(TypedDict, total=False):
    evidence: dict
    priority: str
    report: str


def triage(state):
    e = state["evidence"]
    return {"priority": "모델 검토" if "CONCEPT" in e["signals"] else "데이터 검토"}


def brief(state):
    e = state["evidence"]
    notes = []
    if "DATA" in e["signals"]:
        notes.append("재고 분포 변화가 감지됐습니다. 재고 단위, 입고 시점과 행사 일정을 확인하세요.")
    if "CONCEPT" in e["signals"]:
        r = e["residual"]
        notes.append(f"예측 MAE가 {r['before']:.2f} → {r['after']:.2f} EA로 증가했습니다. "
                     "결품과 행사 영향을 점검한 뒤 재학습 후보를 백테스트하세요.")
    if e["reason"]:
        notes.append("일부 검사가 보류됐습니다. 마감과 예측 누락을 확인하세요.")
    return {"report": state["priority"] + " · " + " ".join(notes)}


def review(evidence):
    graph = StateGraph(Review)
    graph.add_node("triage", triage)
    graph.add_node("brief", brief)
    graph.add_edge(START, "triage")
    graph.add_edge("triage", "brief")
    graph.add_edge("brief", END)
    return graph.compile().invoke({"evidence": evidence})["report"]
