-- Only on the disposable dashboard fixture. Synthetic forecasts use labels to inject known errors.
\set ON_ERROR_STOP on
BEGIN;
CREATE TEMP TABLE injection ON COMMIT DROP AS
WITH series AS (
 SELECT r.run_id,r.sku,r.day,max(r.day) OVER (PARTITION BY sku)-r.day AS age,
        lead(d.demand) OVER (PARTITION BY sku ORDER BY day) AS actual
 FROM ops.run r JOIN mart.daily d USING(run_id)
 WHERE r.site=903 AND r.sku BETWEEN 101 AND 104
)
SELECT * FROM series WHERE age BETWEEN 1 AND 56;

-- Historical rows only. Preserve the current proposal snapshot.
UPDATE mart.daily d SET closing=100+i.age%7+
 CASE WHEN i.sku IN (103,104) AND i.age<=28 THEN 80 ELSE 0 END
FROM injection i WHERE i.run_id=d.run_id;

INSERT INTO ops.forecast
SELECT run_id,day+1,'CQR-v1',0,
       actual-CASE WHEN sku IN (102,104) AND age<=28 THEN 12 ELSE 0 END,
       actual+5
FROM injection;
COMMIT;
