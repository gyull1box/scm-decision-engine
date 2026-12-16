-- psycopg named parameters. Select features before joining any evaluation labels.
WITH inputs AS (
  SELECT f.origin_at, f.site, f.sku, f.anchor_day, f.anchor_run_id, f.horizon,
         f.target_day, f.history_status, f.same_dow_mean, f.mean_7, f.mean_28,
         f.target_dow, f.target_month, f.weekend, f.promo_discount,
         f.lag_1, f.lag_7, f.lag_28, f.std_28,
         f.valid_7, f.valid_28, f.censored_28, f.missing_28,
         f.target_day - 7 * ((f.horizon + 6) / 7) AS seasonal_day
  FROM mart.lightgbm_rows(%(origin)s) f
)
SELECT i.*, h.run_id AS source_run_id,
       CASE WHEN h.status='READY' AND d.closing>0 THEN d.demand END AS seasonal_qty,
       y.run_id AS label_run_id,
       CASE WHEN y.status='READY' AND t.closing>0 AND NOT t.reconstructed
            THEN t.demand END AS actual
FROM inputs i
LEFT JOIN LATERAL (
  SELECT r.run_id,r.status FROM ops.run r
  WHERE r.site=i.site AND r.sku=i.sku AND r.day=i.seasonal_day AND r.as_of<=i.origin_at
  ORDER BY r.as_of DESC LIMIT 1
) h ON true
LEFT JOIN mart.daily d ON d.run_id=h.run_id
LEFT JOIN LATERAL (
  SELECT r.run_id,r.status FROM ops.run r
  WHERE r.site=i.site AND r.sku=i.sku AND r.day=i.target_day AND r.as_of<=%(label_as_of)s
  ORDER BY r.as_of DESC LIMIT 1
) y ON true
LEFT JOIN mart.daily t ON t.run_id=y.run_id
ORDER BY i.site,i.sku,i.horizon
