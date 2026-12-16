-- Synthetic dashboard fixtures for a fresh, disposable DB only.
\set ON_ERROR_STOP on
BEGIN;
INSERT INTO mdm.site(site,tz,cutoff) VALUES(903,'Asia/Seoul','06:00');
INSERT INTO mdm.product
SELECT sku, name,12,24,500 FROM (VALUES
  (101,'Organic Oats'), (102,'Almond Milk'), (103,'Granola'), (104,'Cold Brew')) p(sku,name);
INSERT INTO mdm.route SELECT 903,sku,'Demo vendor',3 FROM mdm.product WHERE sku BETWEEN 101 AND 104;
WITH days AS (
 INSERT INTO ops.run(site,sku,day,as_of,status)
 SELECT 903,sku,((now() AT TIME ZONE 'Asia/Seoul')-interval '6 hours')::date-1-n,
        now()-n*interval '1 day','READY'
 FROM generate_series(0,56) n CROSS JOIN generate_series(101,104) sku
 RETURNING run_id,sku,day
), sales AS (
 SELECT run_id,sku,CASE WHEN day=max(day) OVER () THEN 70+sku-101
      ELSE 22+round(6*sin((day-date '2024-01-01')*1.3))::int +sku-101 END AS q FROM days
)
INSERT INTO mart.daily SELECT run_id,q,0,0,q,q,10+sku-101,false FROM sales;
CREATE TEMP TABLE current_run ON COMMIT DROP AS
 SELECT DISTINCT ON(sku) * FROM ops.run WHERE site=903 ORDER BY sku,day DESC;
INSERT INTO mdm.promotion SELECT 'week-'||sku,site,sku,daterange(day,day+4),as_of-interval '1 day',0.2
 FROM current_run;
INSERT INTO ops.forecast
SELECT run_id,day+n,'CQR-v1',q-8,q,q+12+n%4 FROM current_run
CROSS JOIN generate_series(1,11) n
CROSS JOIN LATERAL (SELECT (ARRAY[55,51,48,35,29,26,33,30,25,23,28])[n]+sku-101 AS q) x;
COMMIT;
