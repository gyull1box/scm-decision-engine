"""Run from the repository root via python -m streamlit run dashboard/app.py."""
import hashlib
from html import escape
import os

import plotly.graph_objects as go
import streamlit as st

from dashboard.client import ApiError, decision_args, error_text, request
from dashboard.guide import CHART, HELP, TERMS, steps

st.set_page_config(page_title="StockPulse · 발주 의사결정", page_icon="📈", layout="wide")
BASE = os.getenv("SCM_API_URL", "http://127.0.0.1:8000")
LABEL = {"PENDING": "검토 대기", "APPROVE": "승인", "EDIT": "수정 확정", "REJECT": "반려",
         "SUPERSEDED": "교체됨", "EXPIRED": "만료", "NO_ORDER": "발주 불필요", "HOLD": "보류"}
TEAL, NAVY = "#087969", "#233f63"
st.html("""
<style>
header[data-testid="stHeader"] {display:none}
[data-testid="stMainBlockContainer"] {padding:1.4rem 3.2% 3rem;max-width:1510px}
[data-testid="stVerticalBlock"] {gap:.8rem}
[data-testid="stVerticalBlockBorderWrapper"] {background:white;border-color:#dde6ea;border-radius:14px}
[data-testid="stHeadingWithActionElements"] h3 {letter-spacing:-.6px;font-size:1.12rem;padding:0}
.brand {font:800 24px Arial;letter-spacing:-.9px;display:flex;align-items:center;gap:10px}
.brand small {font:500 14px sans-serif;letter-spacing:0;color:#52687a;border-left:1px solid #c7d3db;padding-left:14px}
.metric {padding:15px 18px;border-radius:13px;background:white;border:1px solid #dce5e9}
.metric summary,.metric small {color:#486177;display:block;font-size:13px}
.metric summary {cursor:pointer;list-style:none}
.metric summary::after {content:"ⓘ";float:right;font-size:15px;color:#087969}
.metric details[open] summary {color:#087969;font-weight:700}
.metric details p {font-size:13px;line-height:1.55;margin:7px 0;color:#41576a}
.steps {display:grid;grid-template-columns:repeat(3,1fr);background:#e8f5f1;border:1px solid #c8e8de;border-radius:14px;padding:14px 16px;gap:14px}
.steps div {display:flex;align-items:center;gap:12px}
.steps b {color:#087969;font:700 14px Arial;background:white;border-radius:50%;padding:10px}
.steps strong,.steps small {display:block}
.steps strong {font-size:15px;color:#134e45}
.steps small {font-size:13px;color:#42645f}
@media(max-width:760px){.steps {grid-template-columns:1fr;gap:7px;padding:10px 14px}.steps b{padding:6px}.steps small,.steps strong{display:inline}.steps strong{margin-right:9px}}
.metric b {display:block;font-size:27px;line-height:1.6;letter-spacing:-.7px;font-variant-numeric:tabular-nums}
.notice {border:1px solid #f6d4ab;background:#fff7ec;color:#8c480b;padding:12px 16px;border-radius:10px;font-size:14px}
.status {color:#087969;font-size:14px;font-weight:600}
@media(max-width:700px){.brand small {display:none}.metric {padding:10px}}
</style>
""")
st.html("""<div class="brand"><svg width="34" height="34" viewBox="0 0 34 34">
<rect width="34" height="34" rx="10" fill="#087969"/>
<path d="M5 19H11L15 9L20 25L24 15H29" fill="none" stroke="white" stroke-linejoin="round"
stroke-width="2.5"/></svg>StockPulse <small>SCM 발주 의사결정</small></div>""")


def cards(items):
    for col, (label, value, note) in zip(st.columns(len(items)), items):
        with col:
            st.html(f'<div class="metric"><details><summary>{escape(label)}</summary>'
                    f'<p>{escape(TERMS[label])}</p></details><b>{escape(str(value))}</b>'
                    f'<small>{escape(note)}</small></div>')


def chart(data):
    history, future = data["history"], data["forecast"]
    if not future:
        st.warning("권고 당시의 예측 구간이 없어 그래프를 표시할 수 없습니다.")
        return
    fig = go.Figure()
    dates = [r["day"] for r in future]
    fig.add_scatter(x=dates, y=[r["p90"] for r in future], mode="lines",
                    line=dict(width=0), name="P90", showlegend=False)
    fig.add_scatter(x=dates, y=[r["p10"] for r in future], fill="tonexty", mode="lines",
                    fillcolor="rgba(10,159,135,.18)", line=dict(width=0), name="P10 ~ P90",
                    hovertemplate="P10 %{y} EA<extra></extra>")
    fig.add_scatter(x=dates, y=[r["p50"] for r in future], mode="lines+markers",
                    line=dict(color=TEAL, width=2.8), marker=dict(size=5), name="중앙 예측 P50")
    fig.add_scatter(x=[r["day"] for r in history], y=[r["demand"] for r in history],
                    mode="lines+markers", line=dict(color=NAVY, width=2.5), marker=dict(size=5),
                    name="실제 수요", connectgaps=False)
    fig.add_vline(x=dates[0], line_color="#91a5b2", line_dash="dot", line_width=1)
    fig.update_layout(height=280, margin=dict(l=55, r=12, b=0, t=5), hovermode="x unified",
                      legend=dict(orientation="h", y=-.14, x=0, traceorder="reversed"),
                      xaxis=dict(tickformat="%m/%d", nticks=9, showgrid=False),
                      yaxis=dict(rangemode="tozero", gridcolor="#e6edf0", title="EA"),
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, theme=None)


def review(p, user, offline):
    inputs = p["report"].get("inputs", {})
    rules = inputs.get("rules")
    st.subheader("발주 결정", help=HELP["발주 검토"])
    st.caption(f"권고 #{p['id']} · v{p['version']} · {LABEL[p['state']]}")
    if p["state"] != "PENDING":
        if p["action"]:
            st.write(f"{p['actor']} · 최종 {p['final_ea']:,} EA")
            st.text(p["reason"])
        else:
            st.info("승인할 수 없는 상태입니다.")
        return
    if offline or not rules or user["role"] != "approver" or user["actor"] == p["created_by"]:
        st.info("검토 권한과 최신 연결 상태가 필요합니다.")
        return
    key = str(p["id"])
    action = st.radio("처리 방식", ["APPROVE", "EDIT", "REJECT"], format_func=LABEL.get,
                      horizontal=True, key="choice"+key, label_visibility="collapsed")
    qty = p["qty_ea"]
    if action == "EDIT":
        qty = st.number_input("수정 수량 (EA)", min_value=1, value=qty,
                              step=rules["pack"], key="qty"+key)
        st.caption(f"포장 {rules['pack']} EA · 최소 {rules['moq']} EA · 예산 {rules['budget']:,}원")
    if action != "REJECT":
        st.write(f"**{qty:,} EA**  ·  매입 예정액 **{qty*rules['unit']:,}원**")
    else:
        st.write("발주 요청을 생성하지 않습니다.")
    reason = st.text_area("결정 사유", height=82, max_chars=500,
                          placeholder="검토 근거를 입력하세요", key="reason"+key+action)
    if st.button(LABEL[action]+" 처리", type="primary", width="stretch", key="submit"+key):
        try:
            args = decision_args(p, action, reason, qty, st.session_state)
            saved = api(f"/proposals/{p['id']}/decision", **args)
            st.session_state.pop("snapshot", None)
            st.session_state["flash"] = (saved["action"], saved["final_ea"],
                                         saved.get("copilot", {}).get("status"))
            st.rerun()
        except ValueError as exc:
            st.warning(str(exc))
        except ApiError as exc:
            st.error(error_text(exc.status))


def policies():
    try:
        result = api("/dashboard/policies")
    except ApiError as exc:
        st.warning(error_text(exc.status))
        return
    p = result["policies"]
    st.subheader("발주 정책별 운영 KPI", help=HELP["정책 비교"])
    st.caption(f"합성 수요 28일 · 리드타임 {result['paths']}개 경로 평균 · 선택한 품목의 실시간 실적과 별개입니다.")
    selection = st.radio("정책", ["정기 발주", "보정 전", "보정 후"], horizontal=True, index=2)
    keys = {"정기 발주": "periodic", "보정 전": "before", "보정 후": "after"}
    row = p[keys[selection]]
    cards([("납기 준수율", f"{row['otd']:.2%}", "당일 전량 공급 기준"),
           ("재고 회전율", f"{row['turns']:.2f}회", "28일 기준"),
           ("총비용", f"{row['total']:,.0f}원", "매출원가 포함"),
           ("정기 발주 대비 절감", f"{p['periodic']['total']-row['total']:,.0f}원", selection)])
    with st.container(border=True):
        st.subheader("운영비 구성")
        fig = go.Figure()
        for k, name, color in [("holding","보관비",TEAL), ("delay","지연비","#e28d46"),
                               ("ordering","발주비",NAVY), ("expedite","긴급 할증","#9983bc")]:
            fig.add_bar(y=list(keys), x=[p[v][k] for v in keys.values()], orientation="h",
                        marker_color=color, name=name)
        fig.update_layout(barmode="stack", height=225, margin=dict(l=65,r=20,t=0,b=58),
                          yaxis_autorange="reversed", xaxis_ticksuffix="원", legend_orientation="h")
        st.plotly_chart(fig, config={"displayModeBar": False})
        st.caption("위 차트는 공통 매출원가를 제외합니다.")
        st.table([{"정책": k, "OTD": f"{p[v]['otd']:.2%}", "재고 회전": f"{p[v]['turns']:.3f}회",
                   "매출원가": f"{p[v]['cogs']:,}원", "총비용": f"{p[v]['total']:,.0f}원"}
                  for k, v in keys.items()])


def audit(stats):
    cursor = st.session_state.get("cursor")
    try:
        rows = api("/proposals?limit=51" + (f"&before_id={cursor}" if cursor else ""))
    except ApiError as exc:
        st.error(error_text(exc.status))
        return
    st.subheader("권고 및 결정 이력", help=HELP["결정 이력"])
    cards([("검토 대기", stats["pending"], "전체 권고 기준"),
           ("승인", stats["decided"] - stats["edited"] - stats["rejected"], "원안 확정"),
           ("수정 확정", stats["edited"], "수량 변경"),
           ("반려", stats["rejected"], "발주 제외")])
    st.dataframe([{"번호": r["id"], "거점": r["site"], "SKU": r["sku"],
                   "상태": LABEL[r["state"]], "권고 EA": r["qty_ea"], "확정 EA": r["final_ea"],
                   "담당자": r["actor"], "사유": r["reason"],
                   "결정 시각": (r["decided_at"] or "").replace("T", " ")[:19]}
                  for r in rows[:50]], hide_index=True, width="stretch", placeholder="—")
    if cursor and st.button("최신 이력"):
        st.session_state.pop("cursor")
        st.rerun()
    if len(rows) > 50 and st.button("이전 50건"):
        st.session_state.cursor = rows[49]["id"]
        st.rerun()


def report(context, p):
    tid = context["thread_id"]
    if not tid:
        st.info("이 권고에 연결된 코파일럿 보고서가 없습니다.")
        return
    try:
        case = api(f"/copilot/{tid}")
        if not case.get("reports"):
            st.info("보고서를 준비하고 있습니다.")
            return
        st.caption(f"권고 #{p['id']} · 그래프 상태 {case['status']} · 원 권고 기준")
        for key in ("rationale", "executive"):
            with st.container(border=True):
                title, _, text = case["reports"][key].partition("\n")
                st.subheader(title)
                st.text(text)
        names = {"none":"무발주", "standard":"일반", "expedited":"긴급"}
        if case["simulation"]:
            st.table([{"방식": names[k], "P50 미납": v["p50"]["peak_shortage"],
                       "P50 비용": f"{v['p50']['loss']:,}원", "P90 미납": v["p90"]["peak_shortage"],
                       "P90 비용": f"{v['p90']['loss']:,}원"} for k,v in case["simulation"].items()])
        if (not offline and user["role"] == "approver" and p["action"]
                and case["status"] == "WAITING" and st.button("저장된 결정으로 재개")):
            api(f"/copilot/{tid}/resume", body={})
            st.rerun()
    except ApiError as exc:
        st.warning(error_text(exc.status))


mode, notice = st.columns([1, 2.4], vertical_alignment="center")
practice = mode.toggle("발주 체험 모드", value=os.getenv("SCM_PRACTICE") == "1", key="practice")
if practice:
    notice.caption("연습용 합성 데이터 · 이 탭에서만 기록되며 실제 발주와 재학습에는 반영되지 않습니다.")
    from dashboard.workshop import workshop
    workshop(cards, chart)
    st.stop()
notice.caption("업무 모드 · 결정이 서버에 저장됩니다. 연습하려면 발주 체험 모드를 켜세요.")
token = os.getenv("SCM_DASHBOARD_TOKEN") or st.text_input("접근 토큰", type="password", key="token")
identity = hashlib.sha256(token.encode()).hexdigest()
if st.session_state.get("identity") != identity:
    for k in list(st.session_state):
        if k not in ("token", "practice", "practice_log", "practice_round"):
            del st.session_state[k]
    st.session_state.identity = identity
if not token:
    st.stop()


def api(path, **kwargs):
    return request(BASE, token, path, **kwargs)


nav, refresh = st.columns([5,1])
page = nav.segmented_control("메뉴", ["발주 검토","급증 알림","드리프트","코파일럿","정책 비교","결정 이력"],
                             default="발주 검토", label_visibility="collapsed") or "발주 검토"
refresh.button("새로고침", icon=":material/refresh:", width="stretch")
if page == "발주 검토":
    steps(False)
with st.expander("처음 사용하시나요?  ·  화면별 읽는 법과 지표 설명"):
    st.write("연습은 상단의 발주 체험 모드를 켜고 시작하세요. 지표 카드의 제목을 누르면 설명이 펼쳐집니다.")
    for title, explanation in HELP.items():
        st.markdown(f"**{title}**　{explanation}")
    st.write(CHART)
selected = st.session_state.get("selected")
offline = False
try:
    data = api("/dashboard" + (f"?proposal_id={selected}" if selected else ""))
    st.session_state.snapshot = data
except ApiError as exc:
    if exc.status in (401,403):
        st.session_state.pop("snapshot", None)
    data = st.session_state.get("snapshot")
    st.error(error_text(exc.status))
    if not data:
        st.stop()
    offline = True
    st.warning("마지막 조회 화면입니다. 연결 복구 전까지 발주 결정을 차단합니다.")
stats = data["stats"]
user = data["user"]
drift = data.get("drift", [])
if page == "드리프트":
    st.subheader("모델 모니터링 · 최근 알림 30건", help=HELP[page])
    st.caption("같은 거점·SKU의 이전 28일과 최근 28일 비교 · 다음 날 P50 예측 기준")
    if not drift:
        st.info("기록된 드리프트 또는 판정 보류 알림이 없습니다.")
    for row in drift:
        e = row["evidence"]
        labels = {"DATA": "데이터 변화", "CONCEPT": "개념 변화 의심"}
        with st.container(border=True):
            st.subheader(f"{row['day']} · 거점 {row['site']} / SKU {row['sku']}")
            st.text(e["model"])
            if e["signals"]:
                st.warning(" · ".join(labels[s] for s in e["signals"]))
            for field, title in (("stock", "평균 재고"), ("residual", "예측 MAE")):
                item = e.get(field, {})
                if "p" in item:
                    st.write(f"{title}　 **{item['before']:.2f} → {item['after']:.2f} EA**"
                             f"　 KS p값 {item['p']:.3g}　 표본 {item['n_ref']} / {item['n_cur']}")
            if e["reason"]:
                st.info("판정 보류 · " + ", ".join(e["reason"]))
            if e.get("report"):
                st.caption("코파일럿 검토 의견" if e["source"] == "langgraph" else "수동 검토")
                st.text(e["report"])
    st.stop()
if drift and page == "발주 검토":
    st.warning(f"전체 거점의 최근 모니터링 알림 {len(drift)}건 · 드리프트 메뉴에서 확인하세요.")
if "flash" in st.session_state:
    action, qty, status = st.session_state.pop("flash")
    st.success(f"{LABEL[action]} 저장 완료 · 최종 {qty:,} EA")
    if status == "RESUME_PENDING":
        st.warning("결정은 저장됐습니다. 코파일럿 화면에서 재개하세요.")
if page == "정책 비교":
    policies()
    st.stop()
if page == "결정 이력":
    audit(stats)
    st.stop()
if page == "급증 알림":
    st.subheader("최근 수요 급증", help=HELP[page])
    st.caption("최근 30건 · 마감 당시 같은 요일 중앙값 기준")
    if not data["alerts"]:
        st.info("급증 알림이 없습니다.")
    for a in data["alerts"]:
        e = a["evidence"]
        with st.container(border=True):
            st.write(f"**거점 {a['site']}  /  SKU {a['sku']}**　 ·　 {a['day']}　 ·　 권고 #{a['proposal_id'] or '—'}")
            st.write(f"수요 **{e.get('demand')} EA**　 ·　 중앙값 {e.get('median')} EA　 ·　 행사 {len(e.get('promos', []))}건")
    st.stop()
p = data["proposal"]
if not p:
    st.info("아직 발주 권고가 없습니다. 마감 및 권고 생성 후 새로고침하세요.")
    st.stop()
options = {r["id"]: f"#{r['id']}　{r['name']}　·　거점 {r['site']} / SKU {r['sku']}　·　{LABEL[r['state']]}"
           for r in data["options"]}
options.setdefault(p["id"], f"권고 #{p['id']}")
left, right = st.columns([1.35,1])
choice = left.selectbox("발주 권고", list(options), index=list(options).index(p["id"]),
                        format_func=options.get, label_visibility="collapsed", disabled=offline)
if choice != p["id"]:
    st.session_state.selected = choice
    st.rerun()
right.caption(f"{user['actor']}　·　{stats['fetched_at'][:19].replace('T',' ')} 조회　·　검토 대기 {stats['pending']}건")
context = data["context"]
if page == "코파일럿":
    st.caption(HELP[page])
    for row in drift:
        e = row["evidence"]
        if row["run_id"] == p["run_id"] and e["model"] == p["model_uri"] and e.get("report"):
            st.warning(e["report"])
    report(context, p)
    st.stop()
inputs = p["report"].get("inputs", {})
result = p["report"].get("result", {})
cards([("마감 수요", f"{context['demand']:,} EA", str(p["day"])),
       ("현재고", f"{context['closing']:,} EA", f"미입고 {inputs.get('inbound', '—')} EA"),
       ("안전재고", f"{result.get('safety','—')} EA", "주간 검토 기준"),
       ("발주 권고", f"{p['qty_ea']:,} EA", LABEL[p["state"]])])
a = next((a for a in data["alerts"] if a["proposal_id"] == p["id"]), None)
if a:
    e = a["evidence"]
    st.html(f'<div class="notice"><b>수요 급증</b>　동일 요일 중앙값 {escape(str(e.get("median")))} EA → '
            f'{context["demand"]} EA　 ·　프로모션 {len(e.get("promos", []))}건 확인</div>')
if p["report"].get("fallback"):
    st.warning("대체 예측을 사용한 권고입니다.")
main, side = st.columns([2.1,1])
with main, st.container(border=True):
    st.subheader("수요 추이와 예측 구간", help=CHART)
    st.caption(f"실적 14일 · 예측 11일　 /　{p['model_uri']}")
    chart(data)
with side, st.container(border=True):
    review(p, user, offline)
if p["state"] == "HOLD":
    st.warning(f"자동 발주 보류 · {result.get('reason','입력 상태 확인 필요')}")
