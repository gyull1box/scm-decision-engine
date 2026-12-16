"""Synthetic purchasing desk. No API, database or shared mutable session."""
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from dashboard.client import decision_args
from src.optimization.replenish import Rules, recommend


@dataclass(frozen=True)
class Case:
    item: str
    event: str
    hint: str
    action: str
    reason: str
    stock: int
    inbound: int
    backlog: int
    demand: tuple
    median: tuple


CASES = (
    Case("콜드브루", "주말 행사 확정", "행사가 예정대로 진행됩니다. 권고량을 그대로 승인해 보세요.",
         "APPROVE", "행사 일정과 입고 가능일을 확인해 원안대로 발주합니다.", 38, 24, 6,
         (18, 21, 22, 20, 25, 32, 28, 20, 22, 23, 25, 29, 36, 48),
         (28, 27, 30, 31, 43, 48, 45, 27, 24, 22, 25)),
    Case("그래놀라", "추가 진열 요청", "예측 마감 후 매장에서 한 상자를 더 요청했습니다. 수량을 늘려 보세요.",
         "EDIT", "추가 진열 요청을 반영해 발주량을 한 상자 늘립니다.", 52, 12, 0,
         (14, 13, 15, 15, 17, 20, 21, 13, 14, 16, 16, 18, 22, 24),
         (16, 15, 17, 17, 19, 22, 23, 15, 15, 17, 16)),
    Case("아몬드 밀크", "공급사 출고 중지", "공급사가 출고 중지를 통보했습니다. 반려 후 대체 공급처를 검토하세요.",
         "REJECT", "공급사 출고 중지로 현 권고를 반려하고 대체 공급처를 확인합니다.", 69, 0, 0,
         (22, 20, 21, 23, 25, 26, 27, 21, 20, 22, 24, 26, 28, 27),
         (22, 21, 23, 23, 25, 27, 26, 21, 22, 24, 23)),
)


def example(index):
    case = CASES[index]
    rules = Rules(moq=24)
    position = case.stock + case.inbound - case.backlog
    intervals = [(v - 6, v, v + 9) for v in case.median]
    decision = recommend(position, None, intervals, rules=rules)
    if decision.method != "cp_sat" or decision.qty <= 0:
        return None
    proposal = dict(id=index + 1, version=1, state="PENDING", qty_ea=decision.qty,
                    report=dict(inputs=dict(rules=asdict(rules), position=position),
                                result=asdict(decision)))
    close = date(2026, 12, 13)
    def day(offset):
        return (close + timedelta(days=offset)).isoformat()
    return dict(proposal=proposal,
                history=[dict(day=day(i - 13), demand=v) for i, v in enumerate(case.demand)],
                forecast=[dict(day=day(i + 1), p10=a, p50=b, p90=c)
                          for i, (a, b, c) in enumerate(intervals)])


def preview(proposal, action, qty):
    original = proposal["qty_ea"]
    final = {"APPROVE": original, "EDIT": qty, "REJECT": 0}[action]
    inputs = proposal["report"]["inputs"]
    unit = inputs["rules"]["unit"]
    return dict(final=final, amount=unit * final, delta=unit * (final - original),
                balance=inputs["position"] + final - proposal["report"]["result"]["target"])


def finish(records, proposal, action, reason, qty):
    key = proposal["id"]
    if key in records:
        raise ValueError("이미 체험한 권고입니다. 다시 체험하려면 초기화하세요.")
    body = decision_args(proposal, action, reason, qty, {})["body"]
    return {**records, key: dict(action=action, reason=body["reason"],
                                **preview(proposal, action, qty))}
