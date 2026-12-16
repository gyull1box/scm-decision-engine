-- New demo route only. Load after 01, 08 and 09 in an isolated DB.
\set ON_ERROR_STOP on
BEGIN;
INSERT INTO mdm.site(site,tz,cutoff) VALUES(902,'Asia/Seoul','06:00');
INSERT INTO mdm.product VALUES(902,'Event SKU',12,24,500);
INSERT INTO mdm.route VALUES(902,902,'Demo vendor',3);
WITH series AS (
 INSERT INTO ops.run(site,sku,day,as_of,status)
 SELECT 902,902,((now() AT TIME ZONE 'Asia/Seoul')-interval '6 hours')::date-1-7*n,
        now()-n*interval '7 days','READY'
 FROM generate_series(0,8) n RETURNING run_id,day
), qty AS (
 SELECT run_id,CASE WHEN day=max(day) OVER () THEN 70 ELSE 20 END AS q FROM series
)
INSERT INTO mart.daily SELECT run_id,q,0,0,q,q,10,false FROM qty;
SELECT run_id AS rid FROM ops.run WHERE site=902 ORDER BY day DESC LIMIT 1 \gset
INSERT INTO mdm.promotion SELECT 'launch-902',site,sku,daterange(day,day+4),as_of-interval '1 day',0.2
FROM ops.run WHERE run_id=:rid;
INSERT INTO mdm.external_event SELECT 'festival-902',site,as_of-interval '1 day',daterange(day,day+3),
 'local://events/902','지역 축제' FROM ops.run WHERE run_id=:rid;
INSERT INTO ops.forecast
SELECT run_id,day+n,'demo-cqr',20,30,45 FROM ops.run CROSS JOIN generate_series(1,11) n
WHERE run_id=:rid;
COMMIT;
SELECT :rid AS copilot_run_id;
