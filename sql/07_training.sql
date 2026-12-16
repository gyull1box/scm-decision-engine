-- Direct forecasts at daily origins. Each historical feature is frozen at its own origin.
-- Training labels are frozen at the first evaluation origin.
SELECT f.*
FROM generate_series(%(start)s::timestamptz,
                     %(first)s::timestamptz - interval '24 hours',
                     interval '24 hours') AS g(origin)
CROSS JOIN LATERAL mart.lightgbm_rows(g.origin, %(first)s) AS f
ORDER BY f.origin_at, f.site, f.sku, f.horizon
