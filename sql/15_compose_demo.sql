-- Isolated demo only. 141 closes per SKU, 56 matured forecast origins.
INSERT INTO mdm.site(site,tz,cutoff) VALUES(903,'Asia/Seoul','06:00');
INSERT INTO mdm.product
SELECT sku,name,12,24,500 FROM (VALUES
  (101,'Organic Oats'),(102,'Almond Milk'),(103,'Granola'),(104,'Cold Brew')) p(sku,name);
INSERT INTO mdm.route SELECT 903,sku,'Demo vendor',3 FROM generate_series(101,104) sku;
WITH days AS (
  SELECT ((now() AT TIME ZONE 'Asia/Seoul')-interval '6 hours')::date-1-n AS d,
         sku FROM generate_series(0,140) n CROSS JOIN generate_series(101,104) sku
), origins AS (
  INSERT INTO ops.run(site,sku,day,as_of,status)
  SELECT 903,sku,d,((d+1)+time '06:00') AT TIME ZONE 'Asia/Seoul','READY' FROM days
  RETURNING run_id,sku,day
), sales AS (
  SELECT run_id,sku,max(day) OVER ()-day AS age,
         CASE WHEN day=max(day) OVER () THEN 70 ELSE 22+round(4*sin((day-date '2024-01-01')*1.3))::int END
           +sku-101 AS qty FROM origins
)
INSERT INTO mart.daily SELECT run_id,qty,0,0,qty,qty,
 CASE WHEN age=0 THEN 10+sku-101
      WHEN sku IN (103,104) AND age<=28 THEN 180+age%7 ELSE 100+age%7 END,false FROM sales;

INSERT INTO mdm.promotion
SELECT 'demo-'||sku,site,sku,daterange(day,day+4),as_of-interval '1 day',0.2
FROM ops.run WHERE site=903 AND day=(SELECT max(day) FROM ops.run WHERE site=903);
