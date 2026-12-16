"""Streamlit session-only walkthrough, independent of the authenticated client."""
import streamlit as st

from dashboard.guide import CHART, steps
from dashboard.practice import CASES, example, finish, preview

ACTIONS = {"APPROVE": "승인", "EDIT": "수정", "REJECT": "반려"}
WHY = {"APPROVE": "권고량을 그대로 확정합니다.", "EDIT": "수량을 바꾸고 매입액 차이를 확인하세요.",
       "REJECT": "발주량을 0으로 처리합니다. 부족분은 별도 조달을 검토하세요."}


def reset():
    st.session_state.practice_log = {}
    st.session_state.practice_round = st.session_state.get("practice_round", 0) + 1
    st.session_state.practice_index = 0


def choose(i):
    st.session_state.practice_index = i


def workshop(cards, chart):
    steps(True)
    log = st.session_state.setdefault("practice_log", {})
    epoch = st.session_state.get("practice_round", 0)
    left, right = st.columns([4, 1], vertical_alignment="bottom")
    index = left.selectbox(f"발주 사례  ·  {len(log)} / {len(CASES)} 완료", range(len(CASES)),
                           format_func=lambda i: f"{i+1}.  {CASES[i].item}   ·   {CASES[i].event}"
                           + ("   ✓ 완료" if i+1 in log else ""), key="practice_index")
    right.button("처음부터", on_click=reset, disabled=not log, width="stretch",
                 help="이 탭의 체험 기록과 입력값만 초기화합니다.")
    case = CASES[index]
    data = example(index)
    if data is None:
        st.warning("권고를 계산하지 못해 결정을 보류했습니다. 다른 사례를 선택하거나 다시 시도하세요.")
        return
    p = data["proposal"]
    original = p["qty_ea"]
    inputs = p["report"]["inputs"]
    r = inputs["rules"]
    target = p["report"]["result"]["target"]
    pack = r["pack"]
    key = f"lab_{epoch}_{index}_"
    result = log.get(p["id"])
    with st.container(border=True):
        st.markdown(f"**{case.item}**　·　{case.hint}")
        st.caption(f"현재고 {case.stock} + 미입고 {case.inbound} − 미납 {case.backlog} = "
                   f"재고 포지션 {inputs['position']} EA　·　목표 재고 {target} EA")
        if result:
            st.success(f"{ACTIONS[result['action']]} 체험 완료　·　{result['final']:,} EA　·　{result['amount']:,}원")
            st.text(result["reason"])
            st.write(f"권고 대비 매입액 {result['delta']:+,}원　·　목표 재고 대비 {result['balance']:+,} EA")
            if result["action"] == "REJECT":
                st.caption("발주 요청은 생성되지 않습니다. 공급사와 대체 입고 일정을 확인하세요.")
            remaining = [i for i in range(len(CASES)) if i+1 not in log]
            if remaining:
                nxt = remaining[0]
                st.button(f"다음 사례  ·  {CASES[nxt].item}", on_click=choose, args=(nxt,), type="primary")
            else:
                st.info("세 사례를 모두 검토했습니다. 아래 이력을 비교하거나 ‘처음부터’로 다시 연습하세요.")
        else:
            decision, cost = st.columns([1.25, 1])
            with decision:
                st.subheader(f"발주 권고  ·  {original:,} EA")
                action = st.radio("처리 방식", list(ACTIONS), format_func=ACTIONS.get,
                                  index=list(ACTIONS).index(case.action), horizontal=True,
                                  key=key+"action", label_visibility="collapsed")
                qty = original
                if action == "EDIT":
                    qty = st.number_input("수정 수량 (EA)", min_value=1, step=pack,
                                          value=original+pack, key=key+"qty")
                st.caption(WHY[action])
            with cost:
                values = preview(p, action, qty)
                st.metric(f"매입 예정액  ·  {values['final']:,} EA", f"{values['amount']:,}원",
                          delta=f"{values['delta']:+,}원  원안 대비", delta_color="off")
                st.caption(f"포장 {pack} EA · 최소 {r['moq']} EA · 개당 {r['unit']:,}원 · 예산 {r['budget']:,}원")
                st.caption(f"입고 반영 시 목표 재고 대비 {values['balance']:+,} EA")
            reason = st.text_input("결정 사유", value=case.reason if case.action == action else "",
                                   placeholder="선택한 처리 방식의 근거를 적어 보세요.",
                                   max_chars=500, key=key+action)
            if st.button(ACTIONS[action]+" 체험하기", type="primary", width="stretch", key=key+"submit"):
                try:
                    st.session_state.practice_log = finish(log, p, action, reason, qty)
                    st.rerun()
                except ValueError as exc:
                    st.warning(str(exc))
    if log:
        st.subheader("나의 체험 이력")
        st.table([{"품목": CASES[k-1].item, "결정": ACTIONS[v["action"]],
                   "수량": f"{v['final']:,} EA", "매입액": f"{v['amount']:,}원",
                   "원안 대비": f"{v['delta']:+,}원"} for k, v in log.items()])
    st.subheader("권고 근거")
    cards([("마감 수요", f"{case.demand[-1]} EA", "마지막 실적"),
           ("현재고", f"{case.stock} EA", f"미입고 {case.inbound} EA"),
           ("안전재고", f"{p['report']['result']['safety']} EA", "목표 재고에 포함"),
           ("발주 권고", f"{original} EA", f"{original//pack}상자")])
    with st.container(border=True):
        st.subheader("수요 추이와 예측 구간", help=CHART)
        st.caption("합성 실적 14일 · 예시 예측 11일 · 주간 검토와 입고 기간 2~4일을 반영한 OR-Tools 계산")
        chart(data)
        with st.expander("권고량은 어떻게 계산하나요?"):
            st.write(CHART)
            st.write(f"목표 {target} EA에서 재고 포지션 {inputs['position']} EA를 빼면 "
                     f"{target - inputs['position']} EA가 필요합니다. 부족·보관·발주 비용을 함께 비교하고 "
                     f"{pack} EA 단위로 주문할 수 있는 수량 중 {original} EA를 권고했습니다.")
