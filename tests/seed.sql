\set ON_ERROR_STOP on
INSERT INTO raw.sales VALUES('2017-01-05',1,1,7),('2017-01-06',1,1,0),('2017-01-07',1,1,4);
\ir ../sql/03_seed.sql
DO $$
DECLARE rec record; rid bigint;
BEGIN
 FOR rec IN SELECT * FROM raw.sales ORDER BY day LOOP
   rid:=mart.close_day(1,1,rec.day,(rec.day+1+time '06:10') AT TIME ZONE 'Asia/Seoul');
   IF NOT EXISTS(SELECT FROM mart.daily WHERE run_id=rid AND demand=rec.sales AND closing=100
        AND NOT reconstructed) THEN RAISE EXCEPTION 'seed mismatch %',rec.day; END IF;
 END LOOP;
END $$;
