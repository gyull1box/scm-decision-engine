INSERT INTO mdm.site(site,tz,cutoff) VALUES(901,'Asia/Seoul','06:00');
INSERT INTO mdm.product VALUES(901,'Demo SKU',12,24,500);
INSERT INTO mdm.route VALUES(901,901,'Demo vendor',3);
WITH latest AS (
  INSERT INTO ops.run(site,sku,day,as_of,status)
  VALUES(901,901,((now() AT TIME ZONE 'Asia/Seoul')-interval '6 hours')::date-1,now(),'READY')
  RETURNING run_id
)
INSERT INTO mart.daily SELECT run_id,10,0,0,10,10,40,false FROM latest;
INSERT INTO ops.forecast
SELECT run_id,day+n,'demo-cqr',8,10,14 FROM ops.run CROSS JOIN generate_series(1,11) n;
CREATE TABLE ops.ha_journal (id uuid PRIMARY KEY, payload text NOT NULL);
