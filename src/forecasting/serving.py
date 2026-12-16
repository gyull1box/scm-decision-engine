"""MLflow PyFunc entry point. Receives feature rows, never labels."""
from pathlib import Path

import mlflow.pyfunc
import pandas as pd

from .quantiles import QuantileModel
from .seasonal_naive import predict as weekly


class StockPulseModel(mlflow.pyfunc.PythonModel):
    def __init__(self, kind):
        self.kind = kind

    def load_context(self, context):
        if self.kind == "lightgbm":
            self.model = QuantileModel.load(Path(context.artifacts["p50"]).parent)

    def predict(self, context, model_input, params=None):
        results = []
        for row in model_input.to_dict(orient="records"):
            row = {k: None if pd.isna(v) else v for k, v in row.items()}
            if self.kind == "seasonal_naive":
                result = weekly(row)
                values = (result.value,) * 3
            else:
                result = self.model.predict(row)
                values = result.quantiles or (None,) * 3
            results.append(dict(p10=values[0], p50=values[1], p90=values[2],
                                method=result.method, reason=result.reason))
        return pd.DataFrame(results, columns=["p10", "p50", "p90", "method", "reason"])
