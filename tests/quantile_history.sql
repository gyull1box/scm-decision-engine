-- Additional synthetic mart fixture, isolated from the 2025 ERP/WMS test by date.
-- Load once after tests/lightgbm_pipeline.sql in a disposable database.
\set ON_ERROR_STOP on
BEGIN;
INSERT INTO mdm.promotion
SELECT 'q24-'||n,1,1,daterange(d,d+5),
       (d-35+time '06:00') AT TIME ZONE 'Asia/Seoul',0.25
FROM generate_series(0,11) n
CROSS JOIN LATERAL (SELECT date '2024-01-10'+30*n AS d) x;

WITH daily AS (
 INSERT INTO ops.run(site,sku,day,as_of,status)
 SELECT 1,1,date '2024-01-01'+n,
        timestamptz '2024-01-02 06:10+09'+n*interval '24 hours','READY'
 FROM generate_series(0,365) n
 RETURNING run_id,day
), sales AS (
 SELECT run_id,40 + CASE WHEN extract(isodow FROM day)>=6 THEN 14 ELSE 0 END
   + CASE WHEN EXISTS(SELECT FROM mdm.promotion p
                       WHERE p.site=1 AND p.sku=1 AND p.active @> daily.day)
          THEN 24 ELSE 0 END
   + (get_byte(decode(md5(to_char(day,'YYYYMMDD')),'hex'),0) % 13)-6 AS qty
 FROM daily
)
INSERT INTO mart.daily SELECT run_id,qty,0,0,qty,qty,100,false FROM sales;
COMMIT;
