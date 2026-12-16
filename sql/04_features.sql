-- One row per site/sku/business day, evaluated at a single forecast origin.
CREATE FUNCTION mart.features(origin_at timestamptz)
RETURNS TABLE(run_id bigint, site int, sku int, day date, observed bigint,
              censored boolean, estimated numeric, lag7 bigint)
LANGUAGE sql STABLE AS $$
WITH latest AS (
 SELECT DISTINCT ON(r.site,r.sku,r.day) r.run_id,r.site,r.sku,r.day
 FROM ops.run r WHERE r.as_of<=origin_at
 ORDER BY r.site,r.sku,r.day,r.as_of DESC
), base AS (
 SELECT l.*,d.demand,d.closing=0 AS flag FROM latest l JOIN mart.daily d USING(run_id)
), stats AS (
 SELECT b.*,
   avg(demand) FILTER(WHERE NOT flag) OVER w AS typical,
   count(*) FILTER(WHERE NOT flag) OVER w AS n
 FROM base b
 WINDOW w AS (PARTITION BY site,sku,extract(isodow FROM day) ORDER BY day
   RANGE BETWEEN interval '56 days' PRECEDING AND interval '1 day' PRECEDING)
)
SELECT s.run_id,s.site,s.sku,s.day,s.demand,s.flag,
 CASE WHEN NOT s.flag THEN s.demand WHEN s.n>=2 THEN greatest(s.demand,s.typical) END,
 p.demand
FROM stats s LEFT JOIN base p ON p.site=s.site AND p.sku=s.sku AND p.day=s.day-7 AND NOT p.flag
$$;

-- Mature order cohort computed from the normalized projection at its current watermark.
CREATE VIEW mart.order_cohort AS
 SELECT l.line_id,l.site,l.sku,l.ordered_at,l.qty_ea-
   coalesce(sum(a.qty_ea) FILTER(WHERE a.kind='CANCEL'),0) AS net_order_ea
 FROM erp.sales_line l LEFT JOIN erp.adjustment a USING(line_id)
 GROUP BY l.line_id;
