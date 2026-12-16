-- Run in a separate empty test DB. Deterministic sales, including zero-demand days.
\set ON_ERROR_STOP on
\ir ../sql/01_schema.sql
\ir ../sql/02_close.sql
\ir ../sql/04_features.sql
\ir ../sql/05_lightgbm.sql
\ir ../sql/12_retrain.sql
INSERT INTO raw.sales
SELECT date '2025-01-01'+n,1,1,n%10 FROM generate_series(0,59) n;
\ir ../sql/03_seed.sql

DO $$
DECLARE d date; rid bigint;
BEGIN
 FOR d IN SELECT day FROM raw.sales ORDER BY day LOOP
   rid:=mart.close_day(1,1,d,((d+1)+time '06:10') AT TIME ZONE 'Asia/Seoul');
   IF NOT EXISTS(SELECT FROM mart.daily WHERE run_id=rid AND closing=100 AND NOT reconstructed)
   THEN RAISE EXCEPTION 'invalid close for %',d; END IF;
 END LOOP;
END $$;

CREATE TEMP TABLE samples AS
SELECT f.*
FROM generate_series(0,4) AS g(n)
CROSS JOIN LATERAL mart.lightgbm_rows(
  (date '2025-01-29'+g.n+time '06:10') AT TIME ZONE 'Asia/Seoul',
  '2025-03-02 06:10+09',28
) AS f;

DO $$
BEGIN
 IF (SELECT count(*) FROM samples)<>140
 OR (SELECT count(DISTINCT (origin_at,site,sku,horizon)) FROM samples)<>140
 OR EXISTS (
   SELECT FROM samples s
   LEFT JOIN raw.sales y ON y.day=s.target_day AND y.store=s.site AND y.item=s.sku
   LEFT JOIN raw.sales a ON a.day=s.anchor_day AND a.store=s.site AND a.item=s.sku
   WHERE s.y_demand IS DISTINCT FROM y.sales OR s.lag_1 IS DISTINCT FROM a.sales
      OR s.history_status<>'COMPLETE' OR s.target_day<>s.anchor_day+s.horizon
      OR s.valid_28<>28
 ) THEN RAISE EXCEPTION 'end-to-end training sample mismatch'; END IF;
END $$;
SELECT count(DISTINCT origin_at) AS origins,count(*) AS training_rows,
       min(target_day) AS first_target,max(target_day) AS last_target,
       count(*) FILTER (WHERE y_demand=0) AS zero_labels
FROM samples;
