BEGIN;
INSERT INTO mdm.site_alias VALUES ('WMS','WH-01',1),('WMS','WH-1',1);
INSERT INTO raw.inbox(source,event_id,rev,code,kind,sku,occurred,received,qty,uom)
SELECT 'WMS',code,1,code,'IN',1,now(),now(),1,'EA'
FROM (VALUES('WH-01'),('WH-1'),('WH-X')) v(code);
CALL raw.resolve_sites();
CALL raw.resolve_sites();
DO $$
DECLARE rid bigint; i int;
BEGIN
 IF (SELECT count(*) FROM raw.unmapped)<>1 OR
    (SELECT count(*) FROM raw.event WHERE site=1 AND event_id LIKE 'WH-%')<>2
 THEN RAISE EXCEPTION 'alias regression'; END IF;
 FOR i IN 1..14 LOOP
   INSERT INTO ops.run(site,sku,day,as_of,status)
     VALUES(1,1,date '2017-01-07'+i,(date '2017-01-08'+i+time '06:10') AT TIME ZONE 'Asia/Seoul','READY')
     RETURNING run_id INTO rid;
   INSERT INTO mart.daily VALUES(rid,10,0,0,10,10,100,false);
 END LOOP;
 INSERT INTO ops.run(site,sku,day,as_of,status) VALUES(1,1,'2017-01-22','2017-01-23 06:10+09','READY')
 RETURNING run_id INTO rid;
 INSERT INTO mart.daily VALUES(rid,2,0,0,2,2,0,false);
 IF NOT EXISTS(SELECT FROM mart.features('2017-01-23 06:10+09')
   WHERE run_id=rid AND censored AND observed=2 AND estimated=10 AND lag7=10)
 THEN RAISE EXCEPTION 'censor regression'; END IF;
 INSERT INTO raw.event(source,event_id,rev,kind,site,sku,occurred,received,qty,uom,line_id,price_ea,promised)
 VALUES('ERP','oops',1,'ORDER',1,1,'2017-01-23 09:00+09','2017-01-23 09:01+09',1000,'EA','oops',800,'2017-01-24 12:00+09'),
 ('WMS','opening',1,'SNAP',1,1,'2017-01-23 06:00+09','2017-01-23 06:01+09',0,'EA',NULL,NULL,NULL);
 INSERT INTO raw.manifest VALUES(1,1,'2017-01-23','ERP','2017-01-24 06:01+09',1),
 (1,1,'2017-01-23','WMS','2017-01-24 06:01+09',0);
 rid:=mart.close_day(1,1,'2017-01-23','2017-01-24 06:10+09');
 IF NOT EXISTS(SELECT FROM ops.issue WHERE run_id=rid AND rule='GROSS_OUTLIER')
 THEN RAISE EXCEPTION 'outlier regression'; END IF;
END $$;
ROLLBACK;
