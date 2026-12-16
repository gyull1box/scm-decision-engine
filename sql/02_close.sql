CREATE PROCEDURE raw.resolve_sites() LANGUAGE sql AS $$
  INSERT INTO raw.event
  SELECT i.source,i.event_id,i.rev,i.kind,m.site,i.sku,i.occurred,i.received,
         i.qty,i.uom,i.line_id,i.price_ea,i.promised,i.po_line
  FROM raw.inbox i JOIN mdm.site_alias m USING(source,code)
  ON CONFLICT(source,event_id,rev) DO NOTHING;
$$;

-- Single-pair reference implementation. Use REPEATABLE READ for a stable input.
CREATE FUNCTION mart.close_day(p_site int,p_sku int,p_day date,p_asof timestamptz)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
  lo timestamptz; hi timestamptz; rid bigint; opening bigint; closing_qty bigint;
  delta bigint; g bigint; c bigint; r bigint;
BEGIN
  PERFORM pg_advisory_xact_lock(p_site,p_sku);
  SELECT (p_day+cutoff) AT TIME ZONE tz, ((p_day+1)+cutoff) AT TIME ZONE tz
  INTO STRICT lo,hi FROM mdm.site WHERE site=p_site;
  IF p_asof<hi THEN RAISE EXCEPTION 'incomplete day'; END IF;
  SELECT run_id INTO rid FROM ops.run WHERE (site,sku,day,as_of)=(p_site,p_sku,p_day,p_asof);
  IF FOUND THEN RETURN rid; END IF;
  INSERT INTO ops.run(site,sku,day,as_of,status) VALUES(p_site,p_sku,p_day,p_asof,'BLOCKED')
    RETURNING run_id INTO rid;
  -- Select version before applying the event-time boundary.
  CREATE TEMP TABLE facts ON COMMIT DROP AS
  WITH latest AS (
    SELECT DISTINCT ON(source,event_id) * FROM raw.event
    WHERE site=p_site AND sku=p_sku AND received<=p_asof
    ORDER BY source,event_id,rev DESC
  )
  SELECT e.*, e.qty*m.multiplier AS ea
  FROM latest e LEFT JOIN mdm.unit_map m USING(sku,uom)
  WHERE (kind='SNAP' AND occurred<=hi) OR (kind<>'SNAP' AND occurred<hi);

  INSERT INTO ops.issue
  SELECT rid,'UNIT_OR_VALUE',string_agg(source||'/'||event_id,',')
  FROM facts WHERE ea IS NULL OR ea<0 OR (kind<>'SNAP' AND ea=0)
    OR (source='ERP' AND kind NOT IN ('ORDER','CANCEL','RETURN'))
    OR (source='WMS' AND kind NOT IN ('IN','OUT','RESTOCK','SCRAP','SNAP'))
    OR (kind='ORDER' AND (price_ea IS NULL OR price_ea<0 OR promised IS NULL OR promised<occurred))
    OR (kind IN ('ORDER','CANCEL','RETURN','OUT','RESTOCK') AND line_id IS NULL)
  HAVING count(*)>0;

  -- Manifest counts distinct non-snapshot events. Empty file requires explicit zero.
  INSERT INTO ops.issue
  SELECT rid,'FEED_'||s,format('expected=%s actual=%s',expected,n)
  FROM (VALUES ('ERP'),('WMS')) src(s)
  LEFT JOIN LATERAL (
    SELECT expected FROM raw.manifest
    WHERE site=p_site AND sku=p_sku AND day=p_day AND source=s AND received<=p_asof
    ORDER BY received DESC LIMIT 1
  ) a ON true
  CROSS JOIN LATERAL (
    SELECT count(*) n FROM facts WHERE source=s AND occurred>=lo AND kind<>'SNAP'
  ) b WHERE expected IS DISTINCT FROM n;

  INSERT INTO ops.issue
  SELECT rid,'LINE_BALANCE',string_agg(line_id,',') FROM (
    SELECT line_id FROM facts WHERE kind IN ('ORDER','CANCEL','RETURN','OUT','RESTOCK')
    GROUP BY line_id HAVING count(*) FILTER(WHERE kind='ORDER')<>1
      OR min(occurred)<min(occurred) FILTER(WHERE kind='ORDER')
      OR sum(ea) FILTER(WHERE kind IN ('CANCEL','OUT'))>sum(ea) FILTER(WHERE kind='ORDER')
      OR coalesce(sum(ea) FILTER(WHERE kind='RETURN'),0)>coalesce(sum(ea) FILTER(WHERE kind='OUT'),0)
      OR coalesce(sum(ea) FILTER(WHERE kind='RESTOCK'),0)>coalesce(sum(ea) FILTER(WHERE kind='RETURN'),0)
  ) bad HAVING count(*)>0;

  SELECT max(ea) FILTER(WHERE occurred=lo),max(ea) FILTER(WHERE occurred=hi)
    INTO opening,closing_qty FROM facts WHERE kind='SNAP';
  IF opening IS NULL OR EXISTS(
    SELECT occurred FROM facts WHERE kind='SNAP' GROUP BY occurred HAVING count(*)>1
  ) THEN INSERT INTO ops.issue VALUES(rid,'SNAPSHOT','missing opening or conflicting snapshots'); END IF;
  SELECT coalesce(sum(CASE WHEN kind IN ('IN','RESTOCK') THEN ea ELSE -ea END),0)
    INTO delta FROM facts WHERE occurred>=lo AND kind<>'SNAP' AND source='WMS';
  IF opening+delta<0 OR opening+delta<>closing_qty THEN
    INSERT INTO ops.issue VALUES(rid,'STOCK_BALANCE',format('computed=%s reported=%s',opening+delta,closing_qty));
  END IF;
  -- Daily outlier guard. Use one published observation per day, never future revisions.
  SELECT coalesce(sum(ea),0) INTO g FROM facts WHERE kind='ORDER' AND occurred>=lo;
  INSERT INTO ops.issue
  WITH hist AS (
    SELECT DISTINCT ON(day) day,gross FROM ops.run JOIN mart.daily USING(run_id)
    WHERE site=p_site AND sku=p_sku AND day>=p_day-28 AND day<p_day AND as_of<=p_asof
    ORDER BY day,as_of DESC
  )
  SELECT rid,'GROSS_OUTLIER',format('gross=%s mean=%s',g,avg(gross))
  FROM hist HAVING count(*)>=7 AND g>avg(gross)+6*greatest(stddev_samp(gross),1)
    AND g>=10*greatest(avg(gross),1);
  IF EXISTS(SELECT FROM ops.issue WHERE run_id=rid) THEN
    DROP TABLE pg_temp.facts;
    RETURN rid;
  END IF;

  -- Current normalized projection only moves forward. Historical reruns use facts directly.
  IF NOT EXISTS(SELECT FROM ops.run WHERE site=p_site AND sku=p_sku AND status='READY'
                AND (day,as_of)>(p_day,p_asof)) THEN
    DELETE FROM erp.adjustment a USING erp.sales_line l
      WHERE a.line_id=l.line_id AND l.site=p_site AND l.sku=p_sku;
    DELETE FROM wms.movement WHERE site=p_site AND sku=p_sku;
    DELETE FROM wms.snapshot WHERE site=p_site AND sku=p_sku;
    DELETE FROM erp.sales_line WHERE site=p_site AND sku=p_sku;
    INSERT INTO erp.sales_line
      SELECT line_id,site,sku,occurred,promised,ea,price_ea,received FROM facts WHERE kind='ORDER';
    INSERT INTO erp.adjustment
      SELECT event_id,line_id,kind,occurred,received,ea FROM facts WHERE kind IN ('CANCEL','RETURN');
    INSERT INTO wms.movement
      SELECT event_id,site,sku,kind,occurred,received,ea,line_id,po_line
      FROM facts WHERE source='WMS' AND kind<>'SNAP';
    INSERT INTO wms.snapshot
      SELECT site,sku,occurred,received,ea FROM facts WHERE kind='SNAP';
  END IF;
  -- Attribute cancellations to the order cohort, returns to the return day.
  SELECT coalesce(sum(a.ea),0) INTO c FROM facts a JOIN facts o USING(line_id)
    WHERE o.kind='ORDER' AND o.occurred>=lo AND a.kind='CANCEL';
  SELECT coalesce(sum(ea),0) INTO r FROM facts WHERE kind='RETURN' AND occurred>=lo;
  INSERT INTO mart.daily VALUES(rid,g,c,r,g-c,g-c-r,coalesce(closing_qty,opening+delta),closing_qty IS NULL);
  UPDATE ops.run SET status='READY' WHERE run_id=rid;
  INSERT INTO ops.outbox(key,topic,payload) VALUES('daily/'||rid,'daily.ready',jsonb_build_object('run_id',rid));
  DROP TABLE pg_temp.facts;
  RETURN rid;
END $$;
