-- Feedback prioritizes examples for the same close. Never replace actual demand.
WITH decisions AS (
    SELECT DISTINCT ON (p.run_id) p.run_id, f.action
    FROM ops.feedback f JOIN ops.proposal p ON p.id=f.proposal_id
    WHERE f.decided_at <= %(first)s
    ORDER BY p.run_id, f.decided_at DESC, p.id DESC
)
SELECT f.*, d.action AS feedback,
       CASE d.action WHEN 'APPROVE' THEN 1.05 WHEN 'EDIT' THEN 1.25
                     WHEN 'REJECT' THEN 1.10 ELSE 1 END::float8 AS sample_weight
FROM generate_series(%(start)s::timestamptz, %(first)s::timestamptz-interval '24 hours',
                     interval '24 hours') g(origin)
CROSS JOIN LATERAL mart.lightgbm_rows(g.origin, %(first)s) f
LEFT JOIN decisions d ON d.run_id=f.anchor_run_id
ORDER BY f.origin_at,f.site,f.sku,f.horizon;
