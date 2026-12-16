"""Replay each supplier path against all three policies using the same demand."""
import argparse
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from functools import lru_cache
from itertools import product
import json
from pathlib import Path
from statistics import fmean

from src.forecasting.conformal import ordered
from src.optimization.replenish import LEADS, REVIEW, SPAN, Rules, recommend

POLICIES = ("periodic", "before", "after")


@dataclass(frozen=True)
class Inputs:
    day: date
    mean: float | None
    before: tuple
    after: tuple


def load(path):
    rows = {}
    route = None
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        key = row["site"], row["sku"]
        if route is not None and route != key:
            raise ValueError("Provide a single site/SKU")
        route = key
        first_day = date.fromisoformat(row["anchor_day"]) + timedelta(days=1)
        h = row["horizon"]
        if h in rows.setdefault(first_day, {}) or date.fromisoformat(row["target_day"]) != first_day + timedelta(days=h-1):
            raise ValueError("Duplicate or misaligned forecast")
        rows[first_day][h] = row
    days = sorted(rows)
    if len(days) != 28 or (days[-1] - days[0]).days != 27:
        raise ValueError("Expected 28 consecutive origins")
    forecasts, demand = [], []
    for i, day in enumerate(days):
        batch = rows[day]
        actual = batch.get(1, {}).get("actual")
        if type(actual) is not int or actual < 0:
            raise ValueError("Missing or invalid realized demand")
        # Exactly one realized demand per day, never sum the 28 overlapping horizons.
        demand.append(actual)
        if i % REVIEW:
            continue
        mean = batch[1].get("mean_28")
        try:
            mean = float(mean)
        except (TypeError, ValueError):
            mean = None
        def points(field, methods):
            result = []
            for h in range(1, SPAN+1):
                r = batch.get(h, {})
                if r.get("method") not in methods or not ordered(r.get(field)):
                    return ()
                result.append(tuple(r[field]))
            return tuple(result)
        forecasts.append(Inputs(day, mean, points("before", ("cqr", "lightgbm")),
                                points("after", ("cqr",))))
    return forecasts, demand


@lru_cache(maxsize=4096)
def decide(policy, position, inputs, rules):
    if policy not in POLICIES:
        raise ValueError("Unknown policy")
    if policy == "after" and not inputs.after and inputs.before:
        raw = recommend(position, inputs.mean, inputs.before, rules=rules)
        if raw.method == "cp_sat":
            return replace(raw, method="raw_fallback", reason="incomplete_calibration")
        return raw
    return recommend(position, inputs.mean, inputs.after if policy == "after" else inputs.before,
                     periodic=policy == "periodic", rules=rules)


def replay(policy, forecasts, demand, leads, rules=Rules(), initial=200):
    rules.validate()
    if (not demand or len(demand) != len(forecasts)*REVIEW or len(leads) != len(forecasts)
            or any(type(q) is not int or q < 0 for q in demand)
            or any(type(lead) is not int or lead not in LEADS for lead in leads)
            or type(initial) is not int or initial < 0):
        raise ValueError("Invalid simulation inputs")
    stock, backlog = initial, 0
    orders, daily, arrivals = [], [], {}
    for t, q in enumerate(demand):
        stock += arrivals.pop(t, 0)
        if t % REVIEW == 0:
            week = t // REVIEW
            position = stock + sum(arrivals.values()) - backlog
            # The lead realization and today's demand are not arguments to the policy.
            proposal = decide(policy, position, forecasts[week], rules)
            lead = leads[week]
            arrivals[t+lead] = proposal.qty
            orders.append(dict(day=forecasts[week].day.isoformat(), position=position,
                               realized_lead=lead, **asdict(proposal)))
        balance = stock - backlog - q
        stock, backlog = max(balance, 0), max(-balance, 0)
        daily.append(dict(demand=q, on_hand=stock, backlog=backlog,
                          on_time=int(q > 0 and backlog == 0)))
    # Close residual backorders with emergency sourcing after the last deadline.
    volume = sum(demand)
    lines = sum(q > 0 for q in demand)
    avg = fmean(d["on_hand"] for d in daily)
    costs = dict(cogs=volume*rules.unit,
                 holding=sum(d["on_hand"] for d in daily)*rules.holding,
                 delay=sum(d["backlog"] for d in daily)*rules.delay,
                 ordering=sum(o["qty"] > 0 for o in orders)*rules.fixed,
                 expedite=backlog*rules.expedite)
    assert not arrivals and initial + sum(o["qty"] for o in orders) + backlog == volume + stock
    return dict(policy=policy, leads=leads, orders=orders, daily=daily,
                otd=sum(d["on_time"] for d in daily)/lines if lines else None,
                turns=volume/avg if avg else None, avg_stock=avg, ending_stock=stock,
                emergency_qty=backlog, ordered=sum(o["qty"] for o in orders),
                safety=fmean(o["safety"] for o in orders),
                holds=sum(o["method"] == "hold" for o in orders),
                fallbacks=sum(o["method"] == "raw_fallback" for o in orders),
                total=sum(costs.values()), **costs)


def simulate(forecasts, demand, rules=Rules(), initial=200):
    if len(forecasts) != 4:
        raise ValueError("Expected four weekly reviews")
    paths = list(product(LEADS, repeat=4))
    audit = [replay(policy, forecasts, demand, path, rules, initial)
             for path in paths for policy in POLICIES]
    summary = dict(paths=len(paths), initial=initial, volume=sum(demand), rules=asdict(rules))
    for policy in POLICIES:
        group = [r for r in audit if r["policy"] == policy]
        stats = {}
        for k in ("otd", "turns", "avg_stock", "ending_stock", "ordered", "safety",
                  "emergency_qty", "cogs", "holding", "delay", "ordering", "expedite", "total"):
            stats[k] = fmean(r[k] for r in group) if all(r[k] is not None for r in group) else None
        stats["holds"] = sum(r["holds"] for r in group)
        stats["fallbacks"] = sum(r["fallbacks"] for r in group)
        summary[policy] = stats
    summary["status"] = "review" if any(r["holds"] or r["fallbacks"] for r in audit) else "ok"
    summary["paths_cheaper_than_periodic"] = {
        policy: sum(r["total"] < base["total"] for r, base in zip(audit[i::3], audit[::3]))
        for i, policy in enumerate(POLICIES) if i
    }
    return summary, audit


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    inputs = load(args.audit)
    summary, audit = simulate(*inputs)
    sensitivity = {pack: simulate(*inputs, Rules(pack=pack))[0] for pack in (1, 6, 24)}
    sensitivity[12] = summary
    args.out.mkdir(parents=True, exist_ok=False)
    report = json.dumps(summary, indent=2, allow_nan=False)
    (args.out / "summary.json").write_text(report, encoding="utf-8")
    (args.out / "packs.json").write_text(json.dumps(sensitivity, indent=2, allow_nan=False),
                                         encoding="utf-8")
    with (args.out / "paths.jsonl").open("w", encoding="utf-8") as log:
        for row in audit:
            print(json.dumps(row, allow_nan=False), file=log)
    print(report)
    if summary["status"] != "ok":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
