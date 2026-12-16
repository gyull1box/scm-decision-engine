-- D+1 evaluation. Resolve revisions before filtering for quality.
WITH anchor AS (
 SELECT site,sku,day,as_of FROM ops.run
 WHERE run_id=%(run)s AND status='READY' AND as_of<=now()
), revisions AS (
 SELECT DISTINCT ON (r.day) r.day,r.run_id,r.status,r.as_of
 FROM anchor a JOIN ops.run r USING(site,sku)
 WHERE r.day BETWEEN a.day-56 AND a.day AND r.as_of<=a.as_of
 ORDER BY r.day,r.as_of DESC
), clean AS (
 SELECT r.day,r.run_id,r.as_of,d.closing,d.demand
 FROM revisions r JOIN mart.daily d USING(run_id)
 WHERE r.status='READY' AND d.closing>0 AND NOT d.reconstructed
)
SELECT n AS age, x.closing::float8 AS stock,
       (y.demand-f.p50)::float8 AS residual
FROM anchor a CROSS JOIN generate_series(0,55) n
LEFT JOIN clean x ON x.day=a.day-n-1
LEFT JOIN clean y ON y.day=a.day-n AND x.as_of<y.as_of
LEFT JOIN ops.forecast f ON f.run_id=x.run_id AND f.target=y.day AND f.model_uri=%(model)s
ORDER BY n DESC;
