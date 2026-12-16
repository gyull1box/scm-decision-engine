"""Grounded operational and executive reports. No ERP write access."""
import json
import os

import httpx

from src.forecasting.conformal import ordered
from src.optimization.replenish import SPAN


def signal(e):
    if e["samples"] < 4 or e["median"] is None:
        return "INSUFFICIENT_HISTORY"
    baseline = e["median"]
    return "SURGE" if e["demand"] >= max(2 * baseline, baseline + 20) else "NORMAL"


def scenarios(proposal):
    """Compare one order against no order over 11 days at P50 and P90."""
    if proposal["state"] != "PENDING":
        return {}
    inputs = proposal["report"]["inputs"]
    points = inputs.get("forecast", [])
    if len(points) != SPAN or not all(ordered(q) for q in points):
        return {}
    rules = inputs["rules"]
    result = {}
    for name, lead in (("none", None), ("standard", 3), ("expedited", 2)):
        qty = proposal["qty_ea"] if lead else 0
        costs = {}
        for label, column in (("p50", 1), ("p90", 2)):
            # Undated inbound is not counted as available in this stress test.
            balance = inputs["closing"] - inputs["backlog"]
            late, peak, holding = 0, 0, 0
            for day, q in enumerate(points):
                balance += (qty if day == lead else 0) - q[column]
                late += max(-balance, 0)
                peak = max(peak, -balance)
                holding += max(balance, 0)
            cost = (late * rules["delay"] + holding * rules["holding"]
                    + (rules["fixed"] if qty else 0)
                    + (qty * rules["expedite"] if lead == 2 else 0))
            costs[label] = dict(peak_shortage=round(peak, 2), loss=round(cost))
        result[name] = costs
    return result


FOCUS = {
    "supplier": "공급사에 입고 가능일과 긴급 운송 할증을 확인해 주십시오.",
    "promo": "행사 종료 후 남을 재고와 후속 행사 일정을 확인해 주십시오.",
    "inbound": "미입고 발주서별 도착 예정일을 먼저 확인해 주십시오.",
}


def focus(evidence, inputs):
    choices = ["supplier"]
    if evidence["promos"]:
        choices.append("promo")
    if inputs["inbound"]:
        choices.append("inbound")
    model = os.getenv("SCM_OLLAMA_MODEL")
    if model:
        try:
            # Only send categorical flags to the local model. No event text or credentials.
            response = httpx.post("http://127.0.0.1:11434/api/generate", timeout=4, trust_env=False,
                json={"model": model, "stream": False, "format": "json",
                      "prompt": "Select the most urgent SCM check. Return JSON with key focus "
                                "from these applicable checks: " + ", ".join(choices)})
            response.raise_for_status()
            selected = json.loads(response.json()["response"])["focus"]
            if selected in choices:
                return FOCUS[selected], "ollama_selection"
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            pass
        return FOCUS[choices[-1]], "template_fallback"
    return FOCUS[choices[-1]], "template"


def reports(state):
    e, p, sims = state["evidence"], state["proposal"], state["simulation"]
    inputs = p["report"]["inputs"]
    advice, source = focus(e, inputs)
    promos = ", ".join(f"{item['id']} ({item['discount']:.0%})" for item in e["promos"])
    events = ", ".join(item["id"] for item in e["events"])
    header = f"{e['day']} · 거점 {e['site']} / SKU {e['sku']}"
    change = f"수요 {e['demand']} EA, 동일 요일 {e['samples']}회 중앙값 {e['median']:g} EA"
    context = (f"행사 {promos or '미확인'}, 외부 이벤트 {events or '미확인'}. "
               "급증과의 인과관계는 확인되지 않았습니다.")
    stock = (f"재고 {inputs['closing']} EA, 미입고 {inputs['inbound']} EA, "
             f"미납 {inputs['backlog']} EA, 재고위치 {inputs['position']} EA. "
             "시뮬레이션은 미입고 물량을 제외했습니다.")
    if not sims:
        detail = f"발주 대기 미생성 · {p['state']} / {p['report']['result']['reason']}"
        summary = detail
    else:
        normal, urgent, none = (sims[k]["p90"] for k in ("standard", "expedited", "none"))
        delta = urgent["loss"] - normal["loss"]
        detail = (f"권고 {p['qty_ea']} EA, 안전재고 {p['report']['result']['safety']} EA. "
                  f"매입 예정액 {p['qty_ea'] * inputs['rules']['unit']:,}원. "
                  f"11일 P90 부하 시 최대 미납은 무발주 {none['peak_shortage']:g} EA, "
                  f"일반 {normal['peak_shortage']:g} EA, 긴급 {urgent['peak_shortage']:g} EA. "
                  f"검토 기한 {p['expires_at']}. {advice} "
                  f"근거 마감 {p['run_id']}, 권고 {p['id']} v{p['version']}, 모델 {p['model_uri']}.")
        summary = (f"발주 검토 {p['qty_ea']} EA · 11일 P90 부하 시 운영비는 "
                   f"무발주 {none['loss']:,}원, 일반 {normal['loss']:,}원, 긴급 {urgent['loss']:,}원. "
                   f"긴급 전환 시 일반 대비 {delta:+,}원. "
                   + ("긴급 납기 협의를 권합니다." if delta < 0 else "일반 납기를 우선 검토하십시오."))
        if p["report"].get("fallback"):
            detail += " 대체 예측을 사용했습니다."
            summary += " 대체 예측을 사용했습니다."
    return dict(rationale=f"긴급 발주 검토 사유서 · {header}\n{change}\n{context}\n{stock}\n{detail}",
                executive=f"경영진 보고 · {header}\n{change}\n{summary}", source=source)
