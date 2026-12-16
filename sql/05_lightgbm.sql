-- Each origin predicts the current (just opened) business day through day +27.
-- NULL label cutoff = inference. A cutoff requests eligible supervised rows only.
CREATE OR REPLACE FUNCTION mart.lightgbm_rows(
    p_origin timestamptz, p_label_as_of timestamptz DEFAULT NULL,
    p_horizon integer DEFAULT 28
) RETURNS TABLE (
    origin_at timestamptz, site int, sku int, anchor_day date, anchor_run_id bigint,
    horizon int, target_day date, target_dow int, target_month int, weekend int,
    promo_discount numeric, lag_1 bigint, lag_7 bigint, lag_28 bigint,
    mean_7 numeric, mean_28 numeric, std_28 numeric, same_dow_mean numeric,
    valid_7 int, valid_28 int, censored_28 int, missing_28 int,
    stock_ea bigint, stock_reconstructed int, history_status text,
    label_run_id bigint, y_demand bigint
) LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF p_origin IS NULL OR NOT isfinite(p_origin)
     OR p_horizon IS NULL OR p_horizon NOT BETWEEN 1 AND 28
     OR (p_label_as_of IS NOT NULL AND
         (NOT isfinite(p_label_as_of) OR p_label_as_of <= p_origin)) THEN
    RAISE EXCEPTION 'invalid origin, label cutoff or horizon (1..28)' USING ERRCODE='22023';
  END IF;

  RETURN QUERY
  WITH clock AS (
    SELECT s.site, p_origin AT TIME ZONE s.tz AS local_time, s.cutoff
    FROM mdm.site s
  ), anchors AS (
    SELECT c.site, m.sku,
           c.local_time::date - (c.local_time::time < c.cutoff)::int - 1 AS d
    FROM clock c JOIN mdm.route m ON m.site=c.site
  ), versions AS (
    -- Keep BLOCKED until after choosing the newest revision. Never resurrect stale data.
    SELECT DISTINCT ON (r.site,r.sku,r.day)
           r.site,r.sku,r.day,r.run_id,r.status,a.d
    FROM anchors a JOIN ops.run r ON r.site=a.site AND r.sku=a.sku
    WHERE r.day BETWEEN a.d-27 AND a.d AND r.as_of<=p_origin
    ORDER BY r.site,r.sku,r.day,r.as_of DESC
  ), history AS MATERIALIZED (
    SELECT v.*, x.closing,x.reconstructed,
           CASE WHEN x.closing>0 THEN x.demand END AS qty
    FROM versions v JOIN mart.daily x ON x.run_id=v.run_id
    WHERE v.status='READY'
  ), summary AS (
    SELECT h.site,h.sku,h.d,
      max(h.run_id) FILTER (WHERE h.day=h.d) AS anchor_id,
      max(h.closing) FILTER (WHERE h.day=h.d) AS stock,
      max(h.reconstructed::int) FILTER (WHERE h.day=h.d) AS rebuilt,
      max(h.qty) FILTER (WHERE h.day=h.d) AS l1,
      max(h.qty) FILTER (WHERE h.day=h.d-6) AS l7,
      max(h.qty) FILTER (WHERE h.day=h.d-27) AS l28,
      avg(h.qty) FILTER (WHERE h.day>=h.d-6) AS avg7,
      avg(h.qty) AS avg28, stddev_samp(h.qty) AS sd28,
      (count(h.qty) FILTER (WHERE h.day>=h.d-6))::int AS n7,
      count(h.qty)::int AS n28,
      (count(*) FILTER (WHERE h.closing=0))::int AS censored,
      28-count(*)::int AS missing
    FROM history h GROUP BY h.site,h.sku,h.d
  ), weekdays AS (
    SELECT h.site,h.sku,extract(isodow FROM h.day)::int AS dow,avg(h.qty) AS typical
    FROM history h GROUP BY h.site,h.sku,extract(isodow FROM h.day)::int
  ), targets AS (
    SELECT a.site,a.sku,a.d,g.n,a.d+g.n AS target,
           extract(isodow FROM a.d+g.n)::int AS dow
    FROM anchors a CROSS JOIN generate_series(1,p_horizon) g(n)
  )
  SELECT p_origin,t.site,t.sku,t.d,b.anchor_id,t.n,t.target,t.dow,
         extract(month FROM t.target)::int,(t.dow>=6)::int,
         coalesce(p.discount,0),b.l1,b.l7,b.l28,b.avg7,b.avg28,b.sd28,w.typical,
         coalesce(b.n7,0),coalesce(b.n28,0),coalesce(b.censored,0),coalesce(b.missing,28),
         b.stock,b.rebuilt,
         CASE WHEN b.anchor_id IS NULL THEN 'NO_CLOSE'
              WHEN b.n28<7 THEN 'COLD_START'
              WHEN b.n28<28 THEN 'PARTIAL' ELSE 'COMPLETE' END,
         y.run_id,y.demand
  FROM targets t
  LEFT JOIN summary b ON b.site=t.site AND b.sku=t.sku
  LEFT JOIN weekdays w ON w.site=t.site AND w.sku=t.sku AND w.dow=t.dow
  LEFT JOIN LATERAL (
    SELECT max(m.discount) AS discount FROM mdm.promotion m
    WHERE m.site=t.site AND m.sku=t.sku AND m.known_at<=p_origin AND m.active @> t.target
  ) p ON true
  LEFT JOIN LATERAL (
    SELECT r.run_id,r.status FROM ops.run r
    WHERE r.site=t.site AND r.sku=t.sku AND r.day=t.target AND r.as_of<=p_label_as_of
    ORDER BY r.as_of DESC LIMIT 1
  ) label ON true
  LEFT JOIN mart.daily y ON y.run_id=label.run_id AND label.status='READY'
                             AND y.closing>0 AND NOT y.reconstructed
  WHERE p_label_as_of IS NULL
     OR (b.anchor_id IS NOT NULL AND b.n28>=7 AND y.run_id IS NOT NULL);
END $$;
