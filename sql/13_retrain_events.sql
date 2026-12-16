-- Only committed evidence for the selected immutable deployed version.
WITH used AS (
    SELECT unnest(events) AS event FROM ops.retrain_job WHERE registry=%(registry)s
), signals AS (
    SELECT 'alert/'||a.alert_id AS event, 'DRIFT' AS action
    FROM ops.alert a JOIN ops.run r USING(run_id)
    WHERE a.kind='DRIFT:'||%(model)s AND a.evidence->>'status'='DRIFT'
      AND r.status='READY' AND r.as_of<=%(cutoff)s
      AND a.created_at BETWEEN %(cutoff)s::timestamptz-interval '28 days' AND %(cutoff)s
    UNION ALL
    SELECT 'feedback/'||p.id, f.action
    FROM ops.feedback f JOIN ops.proposal p ON p.id=f.proposal_id
    JOIN ops.run r USING(run_id)
    WHERE p.model_uri=%(model)s AND r.status='READY' AND r.as_of<=%(cutoff)s
      AND f.decided_at BETWEEN %(cutoff)s::timestamptz-interval '28 days' AND %(cutoff)s
)
SELECT event,action FROM signals WHERE NOT EXISTS
    (SELECT FROM used WHERE used.event=signals.event)
ORDER BY event;
