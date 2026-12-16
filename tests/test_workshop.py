from dataclasses import replace

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import client, practice


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setenv("SCM_PRACTICE", "1")
    monkeypatch.delenv("SCM_DASHBOARD_TOKEN", raising=False)
    def forbidden(*args, **kwargs):
        pytest.fail("Practice crossed the API boundary")
    monkeypatch.setattr(client, "request", forbidden)
    return AppTest.from_file("dashboard/app.py", default_timeout=30).run()


def test_guided_decisions_and_reset(desk):
    for i, case in enumerate(practice.CASES):
        assert not desk.exception and desk.selectbox[0].value == i
        assert desk.radio[0].value == case.action
        original = practice.example(i)["proposal"]["qty_ea"]
        if i == 1:
            desk.number_input[0].set_value(original + 24)
        desk.button(key=f"lab_0_{i}_submit").click().run()
        assert desk.success and not desk.exception
        log = desk.session_state["practice_log"]
        row = log[i+1]
        assert row["action"] == case.action
        assert row["final"] == [original, original+24, 0][i]
        assert row["amount"] == row["final"] * 500
        assert not desk.radio
        if i < 2:
            desk.button[1].click().run()
    desk.button[0].click().run()
    assert not desk.exception and desk.session_state["practice_log"] == {}
    assert desk.selectbox[0].value == 0 and desk.radio[0].value == "APPROVE"


def test_validation_and_alternative(desk):
    desk.radio[0].set_value("EDIT").run()
    desk.number_input[0].set_value(13)
    desk.text_input[0].set_value("한 상자 추가")
    desk.button[1].click().run()
    assert desk.warning and not desk.session_state["practice_log"]
    desk.radio[0].set_value("REJECT").run()
    desk.button[1].click().run()
    assert desk.warning and not desk.session_state["practice_log"]
    desk.text_input[0].set_value("행사 취소")
    desk.button[1].click().run()
    assert desk.session_state["practice_log"][1]["final"] == 0


def test_duplicate_and_input_failure(monkeypatch):
    p = practice.example(0)["proposal"]
    done = practice.finish({}, p, "APPROVE", "진행", p["qty_ea"])
    with pytest.raises(ValueError):
        practice.finish(done, p, "REJECT", "중복", 0)
    monkeypatch.setattr(practice, "CASES", [replace(practice.CASES[0], median=())])
    assert practice.example(0) is None


def test_unavailable_solver(desk, monkeypatch):
    from src.optimization import replenish
    def fail(*args):
        raise RuntimeError
    monkeypatch.setattr(replenish, "solve", fail)
    desk.run()
    assert desk.warning and not desk.exception and not desk.radio
    assert not desk.session_state["practice_log"]
