import httpx
import pytest
from streamlit.testing.v1 import AppTest

from dashboard import client
from test_approval import auth, call, counts, db, run_id
from test_copilot import case, start


P = dict(id=3, version=2, state="PENDING", qty_ea=48,
         report={"inputs": {"rules": dict(pack=12, unit=500, budget=300000, moq=24)}})


@pytest.mark.parametrize("qty", [0, 12, 25, 48, 612, True, None])
def test_invalid_edit(qty):
    with pytest.raises(ValueError):
        client.decision_args(P, "EDIT", "수요", qty, {})


def test_retry():
    session = {}
    args = client.decision_args(P, "EDIT", " 증가 ", 120, session)
    assert args["headers"]["If-Match"] == '"2"'
    assert args == client.decision_args(P, "EDIT", "증가", 120, session)
    assert args["headers"] != client.decision_args(P, "REJECT", "증가", 120, session)["headers"]
    with pytest.raises(ValueError):
        client.decision_args(P, "APPROVE", " ", 48, session)


@pytest.mark.parametrize("code,data,want", [(401, "html", 401), (409, "{}", 409),
                                            (200, "html", 503), (200, "{}", 502)])
def test_bad_response(monkeypatch, code, data, want):
    monkeypatch.setattr(httpx, "request", lambda *a, **kw: httpx.Response(code, text=data))
    with pytest.raises(client.ApiError) as exc:
        client.request("http://test", "token", "/dashboard")
    assert exc.value.status == want


def test_policy_file(monkeypatch, tmp_path):
    path = "/dashboard/policies"
    assert call(path, user="bad").status_code == 401
    assert call("/dashboard", user="bad").status_code == 401
    monkeypatch.delenv("SCM_POLICY_FILE", raising=False)
    data = call(path).json()
    assert data["source"] == "simulation"
    assert data["policies"]["after"]["total"] == 700264
    file = tmp_path / "broken.json"
    monkeypatch.setenv("SCM_POLICY_FILE", str(file))
    assert call(path).status_code == 503
    file.write_text('{"status":"ok"}')
    assert call(path).status_code == 503


@pytest.mark.parametrize("action", ["APPROVE", "EDIT", "REJECT"])
def test_dashboard_workflow(action, case, db, run_id, monkeypatch):
    proposal = start(run_id, case).json()["proposal"]
    pid = proposal["id"]
    path = f"/dashboard?proposal_id={pid}"
    data = call(path).json()
    assert data["context"]["thread_id"] == str(case)
    assert data["history"][-1]["demand"] == 70
    assert len(data["history"]) == 14 and len(data["forecast"]) == 11
    assert data["alerts"][0]["proposal_id"] == pid
    assert data["forecast"][0]["day"] > data["history"][-1]["day"]
    monkeypatch.setenv("SCM_DASHBOARD_TOKEN", "reviewer"*24)
    def transport(method, url, headers, json, **kw):
        route = httpx.URL(url).raw_path.decode()
        return call(route, json, key=headers.get("Idempotency-Key"),
                    version=int(headers.get("If-Match", '"1"').strip('"')))
    monkeypatch.setattr(httpx, "request", transport)
    at = AppTest.from_file("dashboard/app.py", default_timeout=30).run()
    assert not at.exception and at.get("plotly_chart")
    assert at.radio[0].key == f"choice{pid}"
    at.radio[0].set_value(action).run()
    if action == "EDIT":
        at.number_input[0].set_value(120)
    at.text_area[0].set_value("검토 완료")
    at.button(key=f"submit{pid}").click().run()
    assert not at.exception and at.success
    assert call(path).json()["proposal"]["state"] == action
    assert counts(db, proposal) == {"decisions": 1, "orders": int(action != "REJECT")}
    assert call(f"/copilot/{case}").json()["status"] == action


def test_session_fallback(monkeypatch):
    monkeypatch.setenv("SCM_DASHBOARD_TOKEN", "reviewer"*24)
    data = dict(user={"actor": "buyer", "role": "approver"}, options=[], alerts=[],
                proposal=dict(P, created_by="batch", day="2026-01-01", model_uri="m"),
                context=dict(demand=2, closing=3), forecast=[], history=[],
                stats=dict(pending=1, fetched_at="2026-01-01"))
    monkeypatch.setattr(client, "request", lambda *a: data)
    at = AppTest.from_file("dashboard/app.py", default_timeout=30).run()
    assert at.radio and at.warning and not at.exception
    def fail(*args):
        raise client.ApiError(status)
    monkeypatch.setattr(client, "request", fail)
    status = 503
    at.run()
    assert not at.radio and at.warning and not at.exception
    status = 401
    at.run()
    assert at.error and "snapshot" not in at.session_state and not at.exception
