-- Point-in-time weekday median. Resolve the latest revision BEFORE excluding blocked days.
WITH anchor AS (
 SELECT r.run_id,r.site,r.sku,r.day,r.as_of,d.demand
 FROM ops.run r JOIN mart.daily d USING(run_id)
 WHERE r.run_id=%(run)s
), recent AS (
 SELECT DISTINCT ON (r.day) r.run_id,r.day,r.status
 FROM anchor a JOIN ops.run r ON r.site=a.site AND r.sku=a.sku
 WHERE r.day BETWEEN a.day-56 AND a.day-1 AND (a.day-r.day) %% 7=0
   AND r.as_of<=a.as_of
 ORDER BY r.day,r.as_of DESC
), history AS (
 SELECT count(*) AS samples,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY d.demand) AS median
 FROM recent r JOIN mart.daily d USING(run_id)
 WHERE r.status='READY' AND d.closing>0 AND NOT d.reconstructed
)
SELECT a.site,a.sku,a.day,a.as_of,a.demand,h.samples,h.median,
       coalesce((SELECT jsonb_agg(jsonb_build_object('id',p.promo_id,'discount',p.discount)
                                  ORDER BY p.promo_id)
                 FROM mdm.promotion p WHERE p.site=a.site AND p.sku=a.sku
                 AND p.known_at<=a.as_of AND p.active @> a.day),'[]') AS promos,
       coalesce((SELECT jsonb_agg(jsonb_build_object('id',e.event_id,'summary',left(e.summary,200))
                                  ORDER BY e.event_id)
                 FROM mdm.external_event e WHERE e.site=a.site AND e.known_at<=a.as_of
                 AND e.active @> a.day),'[]') AS events
FROM anchor a CROSS JOIN history h;
