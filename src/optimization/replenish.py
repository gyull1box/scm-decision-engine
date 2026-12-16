"""Weekly order-up-to policies with uncertain demand and 2/3/4-day supply."""
from collections import Counter
from dataclasses import dataclass
from math import ceil
from random import Random

from src.forecasting.conformal import ordered
from src.forecasting.seasonal_naive import valid

REVIEW = 7
LEADS = (2, 3, 4)
SPAN = REVIEW + max(LEADS)


@dataclass(frozen=True)
class Rules:
    pack: int = 12
    moq: int = 12
    unit: int = 500
    budget: int = 300_000
    holding: int = 2
    delay: int = 100
    fixed: int = 1_000
    expedite: int = 200

    def validate(self):
        if (any(type(v) is not int or not 0 <= v <= 10**8 for v in vars(self).values())
                or min(self.pack, self.unit, self.holding, self.delay) == 0):
            raise ValueError("Invalid replenishment limits or costs")


@dataclass(frozen=True)
class Decision:
    qty: int
    safety: int
    target: int
    method: str
    reason: str
    expected_loss: float | None = None


def scenarios(intervals):
    """Paired rank draws in two-day blocks. Daily values are quantile proxies."""
    if (not isinstance(intervals, (list, tuple)) or len(intervals) < SPAN
            or any(not ordered(q) or q[2] > 10**6 for q in intervals[:SPAN])):
        raise ValueError("Invalid demand forecast")
    rng = Random(42)
    counts = Counter()
    for _ in range(128):
        total = 0.0
        for day, values in enumerate(intervals[:SPAN], start=1):
            if day % 2:
                index = rng.choice((0, 1, 1, 1, 2))
            total += values[index]
            if day - REVIEW in LEADS:
                counts[round(total)] += 1
    return counts


def stock_target(counts, rules):
    """Minimizer of the unconstrained single-period asymmetric loss."""
    total = sum(counts.values())
    cumulative = 0
    for demand, weight in sorted(counts.items()):
        cumulative += weight
        if cumulative * (rules.delay + REVIEW * rules.holding) >= rules.delay * total:
            mean = sum(d * n for d, n in counts.items()) / total
            return demand, max(0, ceil(demand - mean))
    raise ValueError("Empty demand distribution")


def solve(counts, position, rules):
    from ortools.sat.python import cp_model

    problem = cp_model.CpModel()
    limit = rules.budget // (rules.unit * rules.pack)
    boxes = problem.new_int_var(0, limit, "boxes")
    placed = problem.new_bool_var("placed")
    qty = boxes * rules.pack
    problem.add(boxes <= limit * placed)
    problem.add(qty >= max(1, rules.moq) * placed)
    # Each scenario contributes max(holding * excess, delay * shortage).
    # The sum is convex. Encode its supporting lines at sorted breakpoints.
    count = sum(counts.values())
    slope = -rules.delay * count
    offset = rules.delay * sum(d * n for d, n in counts.items())
    loss = problem.new_int_var(0, 10**16, "weighted_inventory_loss")
    problem.add(loss >= slope * (position + qty) + offset)
    for d, n in sorted(counts.items()):
        jump = (rules.delay + REVIEW * rules.holding) * n
        slope += jump
        offset -= jump * d
        problem.add(loss >= slope * (position + qty) + offset)
    problem.minimize(loss + count * rules.fixed * placed)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = 2
    status = solver.solve(problem)
    if status != cp_model.OPTIMAL:
        raise RuntimeError(solver.status_name(status))
    return solver.value(boxes) * rules.pack, solver.objective_value / count


def recommend(position, mean_28, intervals=None, *, periodic=False, rules=Rules()):
    """Return a proposal only. Invalid constraints or solver faults require review."""
    try:
        rules.validate()
    except (AttributeError, ValueError):
        return Decision(0, 0, 0, "hold", "invalid_rules")
    if type(position) is not int or abs(position) > 10**7:
        return Decision(0, 0, 0, "hold", "invalid_position")
    if periodic:
        if not valid(mean_28) or mean_28 > 10**6:
            return Decision(0, 0, 0, "hold", "missing_mean")
        target = ceil(mean_28 * (REVIEW + 3 + 1))
        need = max(0, target - position)
        qty = ceil(max(need, rules.moq) / rules.pack) * rules.pack if need else 0
        if qty * rules.unit > rules.budget:
            return Decision(0, ceil(mean_28), target, "hold", "budget_exceeded")
        return Decision(qty, ceil(mean_28), target, "periodic", "one_day_buffer")
    try:
        counts = scenarios(intervals)
    except ValueError:
        return Decision(0, 0, 0, "hold", "missing_or_invalid_quantiles")
    target, safety = stock_target(counts, rules)
    if target > position and max(1, ceil(rules.moq / rules.pack)) * rules.pack * rules.unit > rules.budget:
        return Decision(0, safety, target, "hold", "budget_below_minimum")
    try:
        qty, cost = solve(counts, position, rules)
    except (ImportError, OSError, RuntimeError, ValueError, OverflowError) as exc:
        return Decision(0, safety, target, "hold", f"solver_failure:{type(exc).__name__}")
    if (type(qty) is not int or qty < 0 or qty % rules.pack or (qty and qty < rules.moq)
            or qty * rules.unit > rules.budget or not valid(cost)):
        return Decision(0, safety, target, "hold", "invalid_solution")
    return Decision(qty, safety, target, "cp_sat", "optimal", cost)
