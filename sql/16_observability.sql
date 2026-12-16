-- One MVCC snapshot. Count each alert once per signal, including mixed alerts.
WITH signals AS (
  SELECT count(*) FILTER (WHERE evidence->'signals' ? 'DATA') AS data_count,
         count(*) FILTER (WHERE evidence->'signals' ? 'CONCEPT') AS concept_count,
         count(*) FILTER (WHERE evidence->>'status'='HOLD') AS held
  FROM ops.alert WHERE kind LIKE 'DRIFT:%' AND created_at >= now()-interval '24 hours'
), decisions AS (
  SELECT count(*) FILTER (WHERE state='PENDING') AS pending,
         count(*) FILTER (WHERE state='HOLD') AS holds,
         count(*) FILTER (WHERE state='EXPIRED') AS expired,
         count(*) FILTER (WHERE state='APPROVE') AS approved,
         count(*) FILTER (WHERE state='EDIT') AS edited,
         count(*) FILTER (WHERE state='REJECT') AS rejected
  FROM ops.proposal_history
), evaluation AS (
  SELECT result,extract(epoch FROM created_at) AS evaluated
  FROM ops.retrain_job WHERE status IN ('PROMOTED','RETAINED','ROLLED_BACK')
  ORDER BY created_at DESC,batch DESC LIMIT 1
)
SELECT * FROM signals CROSS JOIN decisions LEFT JOIN evaluation ON true;
