import json
from datetime import date, timedelta
from unittest.mock import Mock

import pytest

from src.optimization import replenish as opt
from src.optimization.simulate import Inputs, decide, load, replay, simulate

QS = ((8, 10, 14),) * 11
DAY = date(2024, 11, 1)
WEEK = Inputs(DAY, 10, QS, QS)


def exhaustive(q, counts, position, rules):
    # Independent direct evaluation, without the CP-SAT supporting lines.
    risk = sum(n * (rules.holding * 7 * max(position+q-d, 0)
                    + rules.delay * max(d-position-q, 0)) for d, n in counts.items())
    return risk / sum(counts.values()) + rules.fixed * (q > 0)


@pytest.mark.parametrize("position", [-10, 0, 80, 200])
@pytest.mark.parametrize("rules", [opt.Rules(), opt.Rules(pack=5, moq=13, budget=15000)])
def test_cp_sat_matches_enumeration(position, rules):
    result = opt.recommend(position, 10, QS, rules=rules)
    assert result.method == "cp_sat"
    counts = opt.scenarios(QS)
    feasible = [0] + [q for q in range(rules.pack, rules.budget // rules.unit + 1, rules.pack)
                      if q >= rules.moq]
    best = min(exhaustive(q, counts, position, rules) for q in feasible)
    assert result.qty in feasible
    assert result.expected_loss == pytest.approx(best)
    assert exhaustive(result.qty, counts, position, rules) == pytest.approx(best)


def test_constant_demand_lead_risk():
    counts = opt.scenarios([(10, 10, 10)] * 11)
    assert counts == {90: 128, 100: 128, 110: 128}
    assert opt.stock_target(counts, opt.Rules()) == (110, 10)
    assert opt.recommend(200, 10, QS).qty == 0
    assert opt.recommend(0, 0, [(0, 0, 0)] * 11).qty == 0


@pytest.mark.parametrize("bad", [None, [], QS[:10], [(2, 1, 3)] * 11,
                                [(-1, 2, 3)] * 11, [(1, 2, float("nan"))] * 11])
def test_invalid_forecast_holds(bad):
    assert opt.recommend(0, 0, bad).method == "hold"


def test_hold_on_invalid_inputs():
    assert opt.recommend(None, 10, QS).reason == "invalid_position"
    assert opt.recommend(0, 10, QS, rules=opt.Rules(pack=0)).method == "hold"
    assert opt.recommend(0, 10, QS, rules=opt.Rules(budget=500)).method == "hold"
    assert opt.recommend(0, None, periodic=True).method == "hold"
    assert opt.recommend(0, 10, periodic=True, rules=opt.Rules(budget=500)).method == "hold"


def test_bad_solver_and_timeout(monkeypatch):
    monkeypatch.setattr(opt, "solve", Mock(side_effect=RuntimeError("UNKNOWN")))
    result = opt.recommend(0, 10, QS)
    assert result.qty == 0 and result.reason.startswith("solver_failure")
    monkeypatch.setattr(opt, "solve", Mock(return_value=(13, 200)))
    assert opt.recommend(0, 10, QS).reason == "invalid_solution"


def test_missing_correction():
    raw = Inputs(DAY, 10, QS, ())
    assert decide("after", 0, raw, opt.Rules()).method == "raw_fallback"
    missing = Inputs(DAY, 10, (), ())
    assert decide("after", 0, missing, opt.Rules()).method == "hold"


def test_cost_timing_and_otd():
    # Four units on day 1: two on hand, two backordered for two nights.
    r = replay("periodic", [Inputs(DAY, 1, (), ())], [4, 0, 2, 0, 0, 0, 0], [2], initial=2)
    assert r["ordered"] == 12 and r["ending_stock"] == 8
    assert r["otd"] == 0.5 and r["delay"] == 400
    assert r["holding"] == 8*5*2 and r["total"] == 3000+400+80+1000
    assert r["turns"] == pytest.approx(6 / (40/7))


def test_terminal_shortfall_and_zero_demand():
    missing = Inputs(DAY, 0, (), ())
    r = replay("after", [missing], [0]*6+[3], [2], initial=0)
    assert r["emergency_qty"] == 3 and r["total"] == 1500+300+600
    assert r["turns"] is None and r["otd"] == 0
    assert replay("periodic", [missing], [0]*7, [2], initial=0)["otd"] is None


def test_same_decision_without_future_information():
    a = replay("before", [WEEK], [10]*7, [2], initial=40)
    b = replay("before", [WEEK], [50]*7, [4], initial=40)
    assert a["orders"][0]["qty"] == b["orders"][0]["qty"]
    with pytest.raises(ValueError):
        replay("before", [WEEK], [10]*7, [8])


def test_all_paths_paired_and_conserved():
    report, rows = simulate([WEEK]*4, [10]*28, initial=45)
    assert len(rows) == 243 and report["status"] == "ok"
    assert len(set(r["leads"] for r in rows)) == 81
    for i in range(0, len(rows), 3):
        group = rows[i:i+3]
        assert len({r["leads"] for r in group}) == 1
        assert group[1]["orders"] == group[2]["orders"]
        for r in group:
            assert 45 + r["ordered"] + r["emergency_qty"] == 280 + r["ending_stock"]


def test_audit_uses_one_realization_per_day(tmp_path):
    path = tmp_path / "audit.jsonl"
    records = []
    for i in range(28):
        for h in range(1, 12):
            records.append(json.dumps(dict(site=1, sku=1, horizon=h, method="cqr",
                mean_28="10", before=[8,10,14], after=[7,10,15],
                anchor_day=str(DAY+timedelta(days=i-1)), target_day=str(DAY+timedelta(days=i+h-1)),
                actual=10 if h == 1 else 999)))
    path.write_text("\n".join(records), encoding="utf-8")
    inputs, demand = load(path)
    assert len(inputs) == 4 and sum(demand) == 280
    path.write_text("\n".join(records + records[:1]), encoding="utf-8")
    with pytest.raises(ValueError):
        load(path)
