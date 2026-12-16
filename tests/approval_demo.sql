-- Demo only. Run once on a dedicated database after 01_schema and 08_approval.
\set ON_ERROR_STOP on
BEGIN;
INSERT INTO mdm.site(site,tz,cutoff) VALUES(901,'Asia/Seoul','06:00');
INSERT INTO mdm.product VALUES(901,'Demo SKU',12,24,500);
INSERT INTO mdm.route VALUES(901,901,'Demo vendor',3);
INSERT INTO ops.run(site,sku,day,as_of,status)
VALUES(901,901,((now() AT TIME ZONE 'Asia/Seoul')-interval '6 hours')::date-1,now(),'READY')
RETURNING run_id \gset
INSERT INTO mart.daily VALUES(:run_id,10,0,0,10,10,40,false);
INSERT INTO ops.forecast
SELECT run_id,day+n,'demo-cqr',8,10,14 FROM ops.run CROSS JOIN generate_series(1,11) n
WHERE run_id=:run_id;
COMMIT;
SELECT :run_id AS demo_run_id;
