"""Weekly point baseline. Inputs come from the as-of feature mart."""
from dataclasses import dataclass
from decimal import Decimal
from math import fsum, isfinite
from typing import Mapping


@dataclass(frozen=True)
class Forecast:
    value: float | None
    method: str
    reason: str


def valid(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return False
    try:
        return isfinite(value) and value >= 0
    except (ValueError, OverflowError):
        return False


def predict(row: Mapping | None) -> Forecast:
    if not row:
        return Forecast(None, "hold", "empty_input")
    status = row.get("history_status")
    if status == "NO_CLOSE":
        return Forecast(None, "hold", "no_close")
    if status not in ("COMPLETE", "PARTIAL", "COLD_START"):
        return Forecast(None, "hold", "invalid_history_status")
    horizon = row.get("horizon")
    if type(horizon) is not int or not 1 <= horizon <= 28:
        return Forecast(None, "hold", "invalid_horizon")
    if valid(row.get("seasonal_qty")):
        return Forecast(float(row["seasonal_qty"]), "seasonal_naive", "same_weekday")
    for key in ("same_dow_mean", "mean_7", "mean_28"):
        if valid(row.get(key)):
            return Forecast(float(row[key]), key, "missing_or_invalid_seasonal_qty")
    return Forecast(None, "hold", "no_valid_history")


def errors(actual, predicted):
    pairs = list(zip(actual, predicted, strict=True))
    if not pairs or not all(valid(a) and valid(p) for a, p in pairs):
        raise ValueError("Expected nonempty, aligned, finite, nonnegative quantities")
    return [float(a) - float(p) for a, p in pairs], fsum(float(a) for a, _ in pairs)


def wmape(actual, predicted):
    """Ratio, not percent. All-zero actuals leave the denominator undefined."""
    residuals, total = errors(actual, predicted)
    return fsum(map(abs, residuals)) / total if total else None


def pinball_loss(actual, predicted, alpha):
    if not valid(alpha) or not 0 < alpha < 1:
        raise ValueError("alpha must be in (0, 1)")
    residuals, _ = errors(actual, predicted)
    q = float(alpha)
    return fsum(max(q * e, (q - 1) * e) for e in residuals) / len(residuals)
