"""Split CQR for weekly demand forecasts, grouped by route and lead horizon."""
from collections import defaultdict
from dataclasses import dataclass
from math import fsum
from pathlib import Path
import json

from .quantiles import Prediction, QuantileModel, fallback
from .seasonal_naive import valid, pinball_loss

# Exact 80% rank with integer arithmetic; always preserve or expand the base interval.
MIN_SAMPLES = 28


def group(row):
    return f"{row['site']}/{row['sku']}/{row['horizon']}"


def ordered(values):
    return (isinstance(values, (list, tuple)) and len(values) == 3
            and all(valid(v) for v in values) and values[0] <= values[1] <= values[2])


def estimate(scores):
    if len(scores) < MIN_SAMPLES or not all(valid(v) for v in scores):
        return None
    rank = (4 * (len(scores) + 1) + 4) // 5
    return sorted(scores)[rank - 1]


def fit(model, rows):
    buckets = defaultdict(list)
    seen = set()
    for row in rows:
        y = row.get("y_demand")
        if not valid(y):
            continue
        pred = model.predict(row)
        if pred.method != "lightgbm" or not ordered(pred.quantiles):
            continue
        key = group(row)
        identity = (key, row["target_day"])
        if identity in seen:
            raise ValueError("Duplicate calibration observation")
        seen.add(identity)
        lo, _, hi = pred.quantiles
        buckets[key].append(max(0.0, lo - float(y), float(y) - hi))
    return {key: {"n": len(values), "delta": estimate(values)}
            for key, values in buckets.items()}


@dataclass
class CalibratedModel:
    base: QuantileModel
    profile: dict

    @classmethod
    def load(cls, directory):
        directory = Path(directory)
        base = QuantileModel.load(directory)
        try:
            profile = json.loads((directory / "profile.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            profile = {}
        return cls(base, profile if isinstance(profile, dict) else {})

    def adjust(self, row, raw):
        if raw.method != "lightgbm":
            return raw
        if not ordered(raw.quantiles):
            return fallback(row, "invalid_base_interval")
        entry = self.profile.get(group(row))
        if (not isinstance(entry, dict) or type(entry.get("n")) is not int
                or entry["n"] < MIN_SAMPLES or not valid(entry.get("delta"))):
            return Prediction(raw.quantiles, "lightgbm", "uncalibrated", raw.crossed)
        lo, mid, hi = raw.quantiles
        delta = float(entry["delta"])
        adjusted = (max(0.0, lo - delta), mid, hi + delta)
        if not ordered(adjusted):
            return Prediction(raw.quantiles, "lightgbm", "invalid_adjustment", raw.crossed)
        return Prediction(adjusted, "cqr", "horizon_adjusted", raw.crossed)

    def predict(self, row):
        return self.adjust(row, self.base.predict(row))


def metrics(pairs, key):
    if not pairs:
        return None
    y = [r["actual"] for r in pairs]
    intervals = [r[key] for r in pairs]
    result = {
        "interval_coverage": sum(q[0] <= a <= q[2] for a, q in zip(y, intervals)) / len(y),
        "mean_width": fsum(q[2] - q[0] for q in intervals) / len(y),
        "paired_rows": len(y),
    }
    for i, level in enumerate((10, 50, 90)):
        result[f"pinball_p{level}"] = pinball_loss(y, [q[i] for q in intervals], level / 100)
    return result


def evaluate(model, rows):
    audit, seen = [], set()
    for row in rows:
        key = (row["origin_at"], group(row))
        if key in seen:
            raise ValueError("Duplicate evaluation observation")
        seen.add(key)
        raw = model.base.predict(row)
        corrected = model.adjust(row, raw)
        audit.append({**row, "before": raw.quantiles, "after": corrected.quantiles,
                      "method": corrected.method, "reason": corrected.reason,
                      "paired": corrected.method == "cqr" and valid(row.get("actual"))})
    pairs = [r for r in audit if r["paired"]]
    result = {side: metrics(pairs, side) for side in ("before", "after")}
    result.update(rows=len(audit), fallback_rows=sum(r["method"] != "cqr" for r in audit),
                  status="ok" if pairs else "hold")
    return result, audit
