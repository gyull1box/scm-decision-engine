"""Direct multi-horizon quantile forecasts with a weekly fallback."""
from dataclasses import dataclass, field
from math import isfinite
from typing import Any

import numpy as np

from .seasonal_naive import predict as weekly, valid

LEVELS = (0.1, 0.5, 0.9)
PARAMS = dict(objective="quantile", num_leaves=15, learning_rate=0.06,
              min_data_in_leaf=8, num_threads=1, deterministic=True,
              force_col_wise=True, seed=42, verbosity=-1)
ROUNDS = 80
FEATURES = (
    "site", "sku", "horizon", "target_dow", "target_month", "weekend",
    "promo_discount", "lag_1", "lag_7", "lag_28", "mean_7", "mean_28",
    "std_28", "same_dow_mean", "valid_7", "valid_28", "censored_28", "missing_28",
)
OPTIONAL = {"lag_1", "lag_7", "lag_28", "mean_7", "same_dow_mean"}
LIMITS = {"horizon": (1, 28), "target_dow": (1, 7), "target_month": (1, 12),
          "weekend": (0, 1), "valid_7": (0, 7), "valid_28": (7, 28),
          "censored_28": (0, 28), "missing_28": (0, 28),
          "site": (0, 2147483646), "sku": (0, 2147483646)}


def vector(row):
    if not row or row.get("history_status") not in ("COMPLETE", "PARTIAL"):
        return None
    for key, (low, high) in LIMITS.items():
        if type(row.get(key)) is not int or not low <= row[key] <= high:
            return None
    if row["valid_28"] + row["missing_28"] + row["censored_28"] != 28:
        return None
    values = []
    for key in FEATURES:
        if key not in row:
            return None
        value = row[key]
        if key in OPTIONAL and value is None:
            values.append(np.nan)
        elif valid(value):
            values.append(float(value))
        else:
            return None
    if row["promo_discount"] > 1 or row["valid_7"] > row["valid_28"]:
        return None
    return values


@dataclass(frozen=True)
class Prediction:
    quantiles: tuple[float, float, float] | None
    method: str
    reason: str
    crossed: bool = False


def fallback(row, cause):
    base = weekly(row)
    points = None if base.value is None else (base.value,) * 3
    return Prediction(points, base.method, f"{cause}/{base.reason}")


@dataclass
class QuantileModel:
    boosters: list[Any] = field(default_factory=list)
    reason: str = "not_trained"
    training_rows: int = 0

    @classmethod
    def load(cls, directory):
        try:
            import lightgbm as lgb
            paths = [directory / f"p{int(q * 100)}.txt" for q in LEVELS]
            if not all(path.is_file() for path in paths):
                return cls(reason="missing_artifact")
            models = [lgb.Booster(model_file=str(path)) for path in paths]
            if any(m.feature_name() != list(FEATURES) for m in models):
                return cls(reason="feature_mismatch")
            return cls(models, "ready")
        except (ImportError, OSError, ValueError, RuntimeError, TypeError) as exc:
            return cls(reason=f"load_failed:{type(exc).__name__}")

    @classmethod
    def fit(cls, rows):
        x, y, weights = [], [], []
        for row in rows:
            values = vector(row)
            if values is not None and valid(row.get("y_demand")):
                weight = row.get("sample_weight", 1)
                if not valid(weight) or not 0 < weight <= 2:
                    return cls(reason="invalid_weight")
                weights.append(float(weight))
                x.append(values)
                y.append(float(row["y_demand"]))
        if len(y) < 28:
            return cls(reason="insufficient_training", training_rows=len(y))
        try:
            import lightgbm as lgb
            data = lgb.Dataset(np.asarray(x), label=y, weight=weights if any(w != 1 for w in weights) else None,
                               feature_name=list(FEATURES),
                               categorical_feature=["site", "sku"], free_raw_data=False)
            models = [lgb.train(dict(PARAMS, alpha=q), data, num_boost_round=ROUNDS)
                      for q in LEVELS]
        except (ImportError, OSError, ValueError, RuntimeError, TypeError) as exc:
            return cls(reason=f"training_failed:{type(exc).__name__}", training_rows=len(y))
        return cls(models, "ready", len(y))

    def predict(self, row):
        values = vector(row)
        if values is None:
            return fallback(row, "invalid_or_sparse_input")
        if len(self.boosters) != 3:
            return fallback(row, self.reason)
        try:
            raw = [float(model.predict(np.asarray([values]), num_threads=1)[0])
                   for model in self.boosters]
        except (RuntimeError, OSError, ValueError, TypeError, IndexError, AttributeError) as exc:
            return fallback(row, f"prediction_failed:{type(exc).__name__}")
        if not all(isfinite(v) and v >= 0 for v in raw):
            return fallback(row, "invalid_prediction")
        ordered = sorted(raw)
        return Prediction(tuple(ordered), "lightgbm", "reordered" if raw != ordered else "ok",
                          raw != ordered)
