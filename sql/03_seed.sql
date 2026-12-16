-- Clean-room demo only. One site, one item. Fill raw.sales before running.
BEGIN;
SET LOCAL TIME ZONE 'Asia/Seoul';
CREATE TEMP TABLE seed ON COMMIT DROP AS
SELECT day,sales,day+time '06:00' AS t,'L/'||to_char(day,'YYYYMMDD') AS line,
       (extract(day FROM day)::int%5=0 AND sales>0)::int AS c,
       (extract(day FROM day)::int%7=0 AND sales>0)::int AS r
FROM raw.sales WHERE store=1 AND item=1;
DO $$
BEGIN
 IF NOT EXISTS(SELECT FROM seed) OR (SELECT max(day)-min(day)+1<>count(*) FROM seed)
 THEN RAISE EXCEPTION 'missing site=1 item=1 or calendar gap'; END IF;
END $$;
INSERT INTO mdm.site(site) VALUES(1);
INSERT INTO mdm.product VALUES(1,'Item 1',12,12,500);
INSERT INTO mdm.route VALUES(1,1,'Supplier A',3);
INSERT INTO mdm.unit_map VALUES(1,'BOX',12),(1,'EA',1);
INSERT INTO mdm.promotion
SELECT 'promo1',1,1,daterange(min(day)+14,min(day)+21),min(t),0.1 FROM seed;
INSERT INTO erp.purchase
SELECT 'P/'||line,1,1,t-(2+extract(day FROM day)::int%3)*interval '1 day',
 t+interval '1 hour',sales-r FROM seed WHERE sales>r;
INSERT INTO raw.event(source,event_id,rev,kind,site,sku,occurred,received,qty,uom,line_id,price_ea,promised,po_line)
SELECT src,k||'/'||line,1,k,1,1,t+offset_h*interval '1 hour',
       t+offset_h*interval '1 hour'+interval '1 minute',q,'EA',
       CASE WHEN k NOT IN ('SNAP','IN') THEN line END,
       CASE WHEN k='ORDER' THEN 800 END,
       CASE WHEN k='ORDER' THEN t+interval '10 hours' END,
       CASE WHEN k='IN' THEN 'P/'||line END
FROM seed CROSS JOIN LATERAL (VALUES
 ('WMS','SNAP',0,100),('WMS','IN',1,sales-r),
 ('ERP','ORDER',2,sales+c),('ERP','CANCEL',3,c),('WMS','OUT',4,sales),
 ('ERP','RETURN',6,r),('WMS','RESTOCK',7,r)
) e(src,k,offset_h,q) WHERE q>0;
INSERT INTO raw.event(source,event_id,rev,kind,site,sku,occurred,received,qty,uom)
SELECT 'WMS','last',1,'SNAP',1,1,max(t)+interval '1 day',max(t)+interval '1 day 1 minute',100,'EA'
FROM seed;
INSERT INTO raw.manifest
SELECT 1,1,day,src,t+interval '1 day 2 minutes',n FROM seed
CROSS JOIN LATERAL (VALUES
 ('ERP',(sales>0)::int+c+r),('WMS',(sales>r)::int+(sales>0)::int+r)
) m(src,n);
COMMIT;
