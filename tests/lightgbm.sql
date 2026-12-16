\set ON_ERROR_STOP on
BEGIN;
SET LOCAL TIME ZONE 'UTC';
-- Existing site 1 uses Asia/Seoul. Create a second route for cold-start isolation.
INSERT INTO mdm.product VALUES(2,'New item',1,1,1);
INSERT INTO mdm.route VALUES(1,2,'S',1);
INSERT INTO mdm.promotion VALUES
 ('early',1,1,'[2025-03-01,2025-03-02)','2025-02-28 08:00+09',0.1),
 ('overlap',1,1,'[2025-03-01,2025-03-02)','2025-03-01 06:10+09',0.2),
 ('late',1,1,'[2025-03-01,2025-03-02)','2025-03-01 06:11+09',0.9);

-- February demand 1..28, then five candidate labels.
WITH inserted AS (
 INSERT INTO ops.run(site,sku,day,as_of,status)
 SELECT 1,1,date '2025-01-31'+n,
        timestamptz '2025-02-01 06:10+09'+n*interval '1 day','READY'
 FROM generate_series(1,33) n RETURNING run_id,day
), quantities AS (
 SELECT run_id,day,CASE WHEN day='2025-03-01' THEN 0 ELSE day-date '2025-01-31' END AS q
 FROM inserted
)
INSERT INTO mart.daily
SELECT run_id,q,0,0,q,q,CASE WHEN day='2025-03-02' THEN 0 ELSE 100 END,day='2025-03-03'
FROM quantities;

CREATE TEMP TABLE before_change ON COMMIT DROP AS
 SELECT * FROM mart.lightgbm_rows('2025-03-01 06:10+09');

-- Later corrections must not change past inputs.
WITH corrected AS (
 INSERT INTO ops.run(site,sku,day,as_of,status) VALUES
 (1,1,'2025-02-22','2025-03-01 06:12+09','READY'),
 (1,1,'2025-02-21','2025-03-01 06:12+09','READY')
 RETURNING run_id,day
)
INSERT INTO mart.daily
SELECT run_id,999,0,0,999,999,CASE WHEN day='2025-02-22' THEN 0 ELSE 50 END,false
FROM corrected;
INSERT INTO ops.run(site,sku,day,as_of,status) VALUES
 (1,1,'2025-02-23','2025-03-01 06:12+09','BLOCKED'),
 (1,1,'2025-02-28','2025-03-01 06:13+09','BLOCKED'),
 (1,1,'2025-03-04','2025-03-05 06:11+09','BLOCKED');

CREATE TEMP TABLE supervised ON COMMIT DROP AS
 SELECT * FROM mart.lightgbm_rows('2025-03-01 06:10+09','2025-03-06 06:10+09');
DO $$
DECLARE x record; invalid int;
BEGIN
 IF (SELECT count(*) FROM before_change)<>56 OR
    (SELECT count(DISTINCT (site,sku,target_day)) FROM before_change)<>56 OR
    EXISTS(SELECT FROM before_change WHERE y_demand IS NOT NULL OR label_run_id IS NOT NULL)
 THEN RAISE EXCEPTION 'inference contract'; END IF;
 IF EXISTS((TABLE before_change EXCEPT ALL SELECT * FROM mart.lightgbm_rows('2025-03-01 06:10+09'))
       UNION ALL (SELECT * FROM mart.lightgbm_rows('2025-03-01 06:10+09') EXCEPT ALL TABLE before_change))
 THEN RAISE EXCEPTION 'future revision leakage'; END IF;
 IF NOT EXISTS(SELECT FROM before_change WHERE sku=1 AND horizon=1 AND
   (anchor_day,target_day,target_dow,weekend,lag_1,lag_7,lag_28,mean_7,mean_28,same_dow_mean,
    valid_7,valid_28,promo_discount,history_status,round(std_28,3)) =
   (date '2025-02-28',date '2025-03-01',6,1,28,22,1,25,14.5,11.5,7,28,0.2,'COMPLETE',8.226))
 OR NOT EXISTS(SELECT FROM before_change WHERE sku=1 AND horizon=28 AND lag_1=28
               AND target_day='2025-03-28' AND promo_discount=0)
 THEN RAISE EXCEPTION 'calendar or rolling features'; END IF;
 IF NOT EXISTS(SELECT FROM before_change WHERE sku=2 AND missing_28=28
               AND history_status='NO_CLOSE' AND lag_1 IS NULL)
 OR NOT EXISTS(SELECT FROM mart.lightgbm_rows('2017-01-08 06:10+09',NULL,1)
               WHERE sku=1 AND valid_28=3 AND mean_7=11.0/3 AND history_status='COLD_START')
 THEN RAISE EXCEPTION 'sparse routes'; END IF;
 SELECT * INTO STRICT x FROM mart.lightgbm_rows('2025-03-01 06:12+09',NULL,1) WHERE sku=1;
 IF (x.history_status,x.valid_28,x.valid_7,x.missing_28,x.censored_28,x.promo_discount)
    IS DISTINCT FROM ('PARTIAL'::text,26,5,1,1,0.9) OR x.lag_7 IS NOT NULL
 THEN RAISE EXCEPTION 'gap or censor handling'; END IF;
 IF NOT EXISTS(SELECT FROM mart.lightgbm_rows('2025-03-01 06:13+09',NULL,1)
               WHERE sku=1 AND history_status='NO_CLOSE' AND lag_1 IS NULL)
 OR NOT EXISTS(SELECT FROM mart.lightgbm_rows('2025-03-01 05:59+09',NULL,1)
               WHERE sku=1 AND anchor_day='2025-02-27')
 THEN RAISE EXCEPTION 'blocked anchor or local cutoff'; END IF;
 IF (SELECT count(*) FROM supervised)<>2
 OR NOT EXISTS(SELECT FROM supervised WHERE horizon=1 AND y_demand=0 AND lag_1=28)
 OR NOT EXISTS(SELECT FROM supervised WHERE horizon=5 AND y_demand=33 AND lag_1=28)
 OR EXISTS(SELECT FROM mart.lightgbm_rows('2025-03-01 06:10+09','2025-03-02 06:09+09'))
 THEN RAISE EXCEPTION 'label eligibility'; END IF;
 FOREACH invalid IN ARRAY ARRAY[0,29,NULL::int] LOOP
   BEGIN
     PERFORM * FROM mart.lightgbm_rows('2025-03-01 06:10+09',NULL,invalid);
     RAISE EXCEPTION 'invalid horizon accepted';
   EXCEPTION WHEN invalid_parameter_value THEN NULL;
   END;
 END LOOP;
 BEGIN
   PERFORM * FROM mart.lightgbm_rows('2025-03-01 06:10+09','2025-03-01 06:10+09');
   RAISE EXCEPTION 'invalid cutoff accepted';
 EXCEPTION WHEN invalid_parameter_value THEN NULL;
 END;
END $$;
SELECT horizon,target_day,lag_1,lag_7,lag_28,round(mean_7,2) AS avg7,
       round(mean_28,2) AS avg28,promo_discount,y_demand FROM supervised ORDER BY horizon;
ROLLBACK;
