"""Validate the latest daily close of a given date before model ingestion."""
import os
import sys
from datetime import date

os.environ.setdefault("GX_ANALYTICS_ENABLED", "false")

import great_expectations as gx
import pandas as pd
import psycopg
from psycopg.rows import dict_row

QUERY = """
WITH latest AS (
 SELECT DISTINCT ON (site,sku) * FROM ops.run
 WHERE day=%s ORDER BY site,sku,as_of DESC
)
SELECT m.site,m.sku,r.run_id,r.status,d.demand,d.closing,
       d.gross-d.cancelled-d.demand AS residual
FROM mdm.route m LEFT JOIN latest r USING(site,sku)
LEFT JOIN mart.daily d USING(run_id)
"""


def check(day: date) -> None:
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
        frame = pd.DataFrame(conn.execute(QUERY, (day,)).fetchall())
    if frame.empty:
        raise SystemExit("No active routes")
    if frame.isna().any().any():
        raise SystemExit("Missing close or incomplete daily row")
    context = gx.get_context(mode="ephemeral")
    context.enable_progress_bars = False
    source = context.data_sources.add_pandas(name="stockpulse")
    asset = source.add_dataframe_asset(name="daily")
    definition = asset.add_batch_definition_whole_dataframe("routes")
    batch = definition.get_batch(batch_parameters={"dataframe": frame})
    exp = gx.expectations
    rules = [
        exp.ExpectColumnValuesToBeInSet(column="status", value_set=["READY"]),
        exp.ExpectColumnValuesToBeUnique(column="run_id"),
        exp.ExpectColumnValuesToBeBetween(column="residual", min_value=0, max_value=0),
    ]
    for col in ("run_id", "status", "demand", "closing", "residual"):
        rules.append(exp.ExpectColumnValuesToNotBeNull(column=col))
    for col in ("demand", "closing"):
        rules.append(exp.ExpectColumnValuesToBeBetween(column=col, min_value=0))
    failed = [str(rule) for rule in rules if not batch.validate(rule).success]
    if failed:
        raise SystemExit("\n".join(failed))
    print(f"{day} PASS ({len(frame)} routes)")


if __name__ == "__main__":
    check(date.fromisoformat(sys.argv[1]))
