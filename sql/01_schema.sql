-- PostgreSQL 15+. Install once in a fresh database.
BEGIN;
CREATE SCHEMA raw;
CREATE SCHEMA mdm;
CREATE SCHEMA erp;
CREATE SCHEMA wms;
CREATE SCHEMA mart;
CREATE SCHEMA ops;

CREATE TABLE raw.sales (
  day date NOT NULL, store int NOT NULL, item int NOT NULL,
  sales int NOT NULL CHECK(sales>=0), PRIMARY KEY(day,store,item)
);
CREATE TABLE mdm.site (
  site int PRIMARY KEY, tz text NOT NULL DEFAULT 'Asia/Seoul',
  cutoff time NOT NULL DEFAULT '06:00'
);
CREATE TABLE mdm.site_alias (
  source text, code text, site int NOT NULL REFERENCES mdm.site,
  PRIMARY KEY(source,code)
);
CREATE TABLE raw.inbox (
  source text, event_id text, rev int, code text NOT NULL,
  kind text, sku int, occurred timestamptz, received timestamptz,
  qty bigint, uom text, line_id text, price_ea numeric(14,2), promised timestamptz,
  po_line text, PRIMARY KEY(source,event_id,rev)
);
CREATE VIEW raw.unmapped AS
 SELECT i.* FROM raw.inbox i LEFT JOIN mdm.site_alias m USING(source,code)
 WHERE m.site IS NULL;
CREATE TABLE mdm.product (
  sku int PRIMARY KEY, name text NOT NULL, pack int NOT NULL CHECK(pack>0),
  moq int NOT NULL CHECK(moq>=0), unit_cost numeric(14,2) NOT NULL CHECK(unit_cost>=0)
);
CREATE TABLE mdm.unit_map (
  sku int REFERENCES mdm.product, uom text,
  multiplier int NOT NULL CHECK(multiplier>0),
  CHECK(uom <> 'EA' OR multiplier=1), PRIMARY KEY(sku,uom)
);
CREATE TABLE mdm.route (
  site int REFERENCES mdm.site, sku int REFERENCES mdm.product,
  supplier text NOT NULL, lead_days int NOT NULL CHECK(lead_days>0),
  PRIMARY KEY(site,sku)
);
CREATE TABLE mdm.promotion (
  promo_id text PRIMARY KEY, site int NOT NULL, sku int NOT NULL,
  active daterange NOT NULL CHECK(NOT isempty(active)), known_at timestamptz NOT NULL,
  discount numeric(5,4) NOT NULL CHECK(discount BETWEEN 0 AND 1),
  FOREIGN KEY(site,sku) REFERENCES mdm.route
);
CREATE TABLE mdm.external_event (
  event_id text PRIMARY KEY, site int REFERENCES mdm.site NOT NULL,
  known_at timestamptz NOT NULL, active daterange NOT NULL,
  source_uri text NOT NULL, summary text NOT NULL
);
CREATE TABLE erp.purchase (
  po_line text PRIMARY KEY, site int NOT NULL, sku int NOT NULL,
  ordered_at timestamptz NOT NULL, due_at timestamptz NOT NULL,
  qty_ea bigint NOT NULL CHECK(qty_ea>0), CHECK(due_at>=ordered_at),
  FOREIGN KEY(site,sku) REFERENCES mdm.route
);

-- Transport is typed, but business errors must survive landing.
CREATE TABLE raw.event (
  source text NOT NULL CHECK(source IN ('ERP','WMS')),
  event_id text NOT NULL, rev int NOT NULL CHECK(rev>0),
  kind text NOT NULL, site int NOT NULL, sku int NOT NULL,
  occurred timestamptz NOT NULL, received timestamptz NOT NULL,
  qty bigint, uom text, line_id text, price_ea numeric(14,2), promised timestamptz,
  po_line text, PRIMARY KEY(source,event_id,rev)
);
CREATE INDEX ON raw.event(site,sku,occurred,received);
CREATE TABLE raw.manifest (
  site int, sku int, day date, source text CHECK(source IN ('ERP','WMS')),
  received timestamptz, expected int NOT NULL CHECK(expected>=0),
  PRIMARY KEY(site,sku,day,source,received)
);

-- Current projection. line_id is globally unique in this demo.
CREATE TABLE erp.sales_line (
  line_id text PRIMARY KEY, site int NOT NULL, sku int NOT NULL,
  ordered_at timestamptz NOT NULL, promised timestamptz NOT NULL,
  qty_ea bigint NOT NULL CHECK(qty_ea>0), price_ea numeric(14,2) NOT NULL CHECK(price_ea>=0),
  known_at timestamptz NOT NULL, CHECK(promised>=ordered_at),
  FOREIGN KEY(site,sku) REFERENCES mdm.route, UNIQUE(line_id,site,sku)
);
CREATE TABLE erp.adjustment (
  event_id text PRIMARY KEY, line_id text NOT NULL REFERENCES erp.sales_line,
  kind text NOT NULL CHECK(kind IN ('CANCEL','RETURN')),
  occurred timestamptz NOT NULL, known_at timestamptz NOT NULL,
  qty_ea bigint NOT NULL CHECK(qty_ea>0)
);
CREATE TABLE wms.movement (
  event_id text PRIMARY KEY, site int NOT NULL, sku int NOT NULL,
  kind text NOT NULL CHECK(kind IN ('IN','OUT','RESTOCK','SCRAP')),
  occurred timestamptz NOT NULL, known_at timestamptz NOT NULL,
  qty_ea bigint NOT NULL CHECK(qty_ea>0), line_id text, po_line text REFERENCES erp.purchase,
  FOREIGN KEY(site,sku) REFERENCES mdm.route,
  FOREIGN KEY(line_id,site,sku) REFERENCES erp.sales_line(line_id,site,sku),
  CHECK(kind NOT IN ('OUT','RESTOCK') OR line_id IS NOT NULL)
);
CREATE TABLE wms.snapshot (
  site int, sku int, taken_at timestamptz, known_at timestamptz NOT NULL,
  on_hand bigint NOT NULL CHECK(on_hand>=0),
  PRIMARY KEY(site,sku,taken_at), FOREIGN KEY(site,sku) REFERENCES mdm.route
);
CREATE INDEX ON erp.sales_line(site,sku,ordered_at);
CREATE INDEX ON erp.adjustment(line_id,occurred);
CREATE INDEX ON wms.movement(site,sku,occurred);
CREATE INDEX ON wms.movement(line_id);

CREATE TABLE ops.run (
  run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  site int NOT NULL, sku int NOT NULL, day date NOT NULL, as_of timestamptz NOT NULL,
  status text NOT NULL CHECK(status IN ('BLOCKED','READY')),
  FOREIGN KEY(site,sku) REFERENCES mdm.route, UNIQUE(site,sku,day,as_of)
);
CREATE TABLE ops.issue (
  run_id bigint REFERENCES ops.run, rule text, detail text NOT NULL, PRIMARY KEY(run_id,rule)
);
CREATE TABLE mart.daily (
  run_id bigint PRIMARY KEY REFERENCES ops.run,
  gross bigint NOT NULL, cancelled bigint NOT NULL, returned bigint NOT NULL,
  demand bigint NOT NULL CHECK(demand>=0), net_sales bigint NOT NULL,
  closing bigint NOT NULL CHECK(closing>=0), reconstructed boolean NOT NULL,
  CHECK(demand=gross-cancelled AND net_sales=demand-returned)
);
CREATE TABLE ops.forecast (
  run_id bigint REFERENCES mart.daily, target date, model_uri text,
  p10 numeric NOT NULL, p50 numeric NOT NULL, p90 numeric NOT NULL,
  CHECK(0<=p10 AND p10<=p50 AND p50<=p90), PRIMARY KEY(run_id,target,model_uri)
);
CREATE TABLE ops.alert (
  alert_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id bigint NOT NULL REFERENCES mart.daily, kind text NOT NULL,
  evidence jsonb NOT NULL, created_at timestamptz DEFAULT now() NOT NULL, UNIQUE(run_id,kind)
);
CREATE TABLE ops.proposal (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, run_id bigint NOT NULL REFERENCES mart.daily,
  version int NOT NULL CHECK(version>0), model_uri text NOT NULL, policy text NOT NULL,
  qty_ea bigint NOT NULL CHECK(qty_ea>=0), report jsonb NOT NULL, expires_at timestamptz NOT NULL,
  UNIQUE(run_id,version)
);
CREATE TABLE ops.feedback (
  proposal_id bigint PRIMARY KEY REFERENCES ops.proposal, actor text NOT NULL,
  action text NOT NULL CHECK(action IN ('APPROVE','EDIT','REJECT')),
  final_ea bigint NOT NULL CHECK(final_ea>=0), reason text NOT NULL,
  decided_at timestamptz NOT NULL DEFAULT now(), CHECK(action<>'REJECT' OR final_ea=0)
);
CREATE TABLE ops.outbox (
  key text PRIMARY KEY, topic text NOT NULL, payload jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), sent_at timestamptz, attempts int NOT NULL DEFAULT 0
);
CREATE INDEX ON ops.outbox(created_at) WHERE sent_at IS NULL;
COMMIT;
