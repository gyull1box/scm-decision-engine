-- Apply once after 01_schema.sql. Existing rows remain readable.
BEGIN;
ALTER TABLE ops.proposal
  ADD COLUMN created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  ADD COLUMN created_by text NOT NULL DEFAULT 'legacy',
  ADD COLUMN request_key uuid UNIQUE,
  ADD COLUMN request_body jsonb;
ALTER TABLE ops.feedback ADD COLUMN request_key uuid UNIQUE;
CREATE INDEX movement_po ON wms.movement(po_line) WHERE kind='IN';
CREATE INDEX purchase_route ON erp.purchase(site,sku);

-- WMS transfers and ERP lines are the current projection of the last successful close.
-- Aggregate per PO and order line before summing to avoid multiplying quantities.
CREATE VIEW ops.order_inputs AS
SELECT r.run_id,r.site,r.sku,r.day,r.as_of,r.status,d.closing,d.reconstructed,
       m.pack,m.moq,m.unit_cost,t.lead_days,t.supplier,
       ((r.day+2)+s.cutoff) AT TIME ZONE s.tz AS next_close,
       coalesce(p.inbound,0)::bigint AS inbound,coalesce(b.backlog,0)::bigint AS backlog
FROM ops.run r
JOIN mart.daily d USING(run_id)
JOIN mdm.site s USING(site)
JOIN mdm.product m USING(sku)
JOIN mdm.route t USING(site,sku)
LEFT JOIN LATERAL (
  SELECT sum(greatest(o.qty_ea-coalesce(x.received,0),0)) AS inbound
  FROM erp.purchase o
  LEFT JOIN LATERAL (
    SELECT sum(qty_ea) received FROM wms.movement
    WHERE po_line=o.po_line AND kind='IN' AND site=o.site AND sku=o.sku
  ) x ON true
  WHERE o.site=r.site AND o.sku=r.sku AND o.ordered_at<=clock_timestamp()
) p ON true
LEFT JOIN LATERAL (
  SELECT sum(greatest(l.qty_ea-coalesce(a.cancelled,0)-coalesce(w.shipped,0),0)) AS backlog
  FROM erp.sales_line l
  LEFT JOIN LATERAL (
    SELECT sum(qty_ea) cancelled FROM erp.adjustment
    WHERE line_id=l.line_id AND kind='CANCEL'
  ) a ON true
  LEFT JOIN LATERAL (
    SELECT sum(qty_ea) shipped FROM wms.movement
    WHERE line_id=l.line_id AND kind='OUT'
  ) w ON true
  WHERE l.site=r.site AND l.sku=r.sku
) b ON true;

CREATE VIEW ops.proposal_history AS
SELECT p.id,p.run_id,r.site,r.sku,r.day,p.version,p.model_uri,p.policy,p.qty_ea,
       p.report,p.created_at,p.created_by,p.expires_at,
       f.actor,f.action,f.final_ea,f.reason,f.decided_at,
       CASE
         WHEN f.action IS NOT NULL THEN f.action
         WHEN p.version < (SELECT max(version) FROM ops.proposal WHERE run_id=p.run_id)
           OR p.run_id <> (SELECT run_id FROM ops.run WHERE site=r.site AND sku=r.sku
                           ORDER BY day DESC,as_of DESC LIMIT 1) THEN 'SUPERSEDED'
         WHEN p.expires_at<=clock_timestamp() THEN 'EXPIRED'
         WHEN p.policy='hold' THEN 'HOLD'
         WHEN p.qty_ea=0 THEN 'NO_ORDER'
         ELSE 'PENDING'
       END AS state
FROM ops.proposal p JOIN ops.run r ON r.run_id=p.run_id
LEFT JOIN ops.feedback f ON f.proposal_id=p.id;
COMMIT;
