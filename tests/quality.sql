\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL TIME ZONE 'Asia/Seoul';
INSERT INTO mdm.site(site) VALUES(1);
INSERT INTO mdm.product VALUES(1,'Sample',12,12,500);
INSERT INTO mdm.route VALUES(1,1,'S',3);
INSERT INTO mdm.unit_map VALUES(1,'EA',1),(1,'BOX',12);
INSERT INTO raw.event(source,event_id,rev,kind,site,sku,occurred,received,qty,uom,line_id,price_ea,promised)
VALUES
('WMS','open',1,'SNAP',1,1,'2025-01-01 06:00','2025-01-01 06:01',10,'EA',NULL,NULL,NULL),
('WMS','receipt',1,'IN',1,1,'2025-01-01 07:00','2025-01-01 07:01',2,'BX',NULL,NULL,NULL),
('ERP','sale',1,'ORDER',1,1,'2025-01-01 08:00','2025-01-01 08:01',10,'EA','A',800,'2025-01-02 12:00'),
('ERP','cancel',1,'CANCEL',1,1,'2025-01-01 09:00','2025-01-01 09:01',2,'EA','A',NULL,NULL),
('WMS','ship',1,'OUT',1,1,'2025-01-01 10:00','2025-01-01 10:01',8,'EA','A',NULL,NULL),
('ERP','return',1,'RETURN',1,1,'2025-01-02 01:00','2025-01-02 01:01',1,'EA','A',NULL,NULL),
('WMS','usable',1,'RESTOCK',1,1,'2025-01-02 05:59','2025-01-02 06:15',1,'EA','A',NULL,NULL),
('WMS','next',1,'IN',1,1,'2025-01-02 06:00','2025-01-02 06:01',99,'EA',NULL,NULL,NULL),
('WMS','receipt',2,'IN',1,1,'2025-01-01 07:00','2025-01-02 06:10',2,'BOX',NULL,NULL,NULL),
('WMS','end',1,'SNAP',1,1,'2025-01-02 06:00','2025-01-02 06:30',28,'EA',NULL,NULL,NULL),
('WMS','end',2,'SNAP',1,1,'2025-01-02 06:00','2025-01-02 06:40',27,'EA',NULL,NULL,NULL),
('ERP','cancel',2,'CANCEL',1,1,'2025-01-01 09:00','2025-01-02 06:50',3,'EA','A',NULL,NULL);
INSERT INTO raw.manifest VALUES
(1,1,'2025-01-01','ERP','2025-01-02 06:01',3),
(1,1,'2025-01-01','WMS','2025-01-02 06:01',3);

DO $$
DECLARE a bigint; b bigint; c bigint; d bigint; e bigint; f bigint;
BEGIN
 a:=mart.close_day(1,1,'2025-01-01','2025-01-02 06:05');
 b:=mart.close_day(1,1,'2025-01-01','2025-01-02 06:12');
 c:=mart.close_day(1,1,'2025-01-01','2025-01-02 06:20');
 d:=mart.close_day(1,1,'2025-01-01','2025-01-02 06:35');
 e:=mart.close_day(1,1,'2025-01-01','2025-01-02 06:45');
 f:=mart.close_day(1,1,'2025-01-01','2025-01-02 06:55');
 IF NOT EXISTS(SELECT FROM ops.issue WHERE run_id=a AND rule='UNIT_OR_VALUE')
 OR NOT EXISTS(SELECT FROM ops.issue WHERE run_id=b AND rule='FEED_WMS')
 OR NOT EXISTS(SELECT FROM mart.daily WHERE run_id=c AND reconstructed AND closing=27)
 OR NOT EXISTS(SELECT FROM ops.issue WHERE run_id=d AND rule='STOCK_BALANCE')
 OR NOT EXISTS(SELECT FROM mart.daily WHERE run_id=e AND NOT reconstructed AND
   (gross,cancelled,returned,demand,net_sales,closing)=(10,2,1,8,7,27))
 OR NOT EXISTS(SELECT FROM ops.issue WHERE run_id=f AND rule='LINE_BALANCE')
 OR (SELECT count(*) FROM wms.movement WHERE site=1 AND sku=1)<>3
 OR mart.close_day(1,1,'2025-01-01','2025-01-02 06:45')<>e
 OR (SELECT count(*) FROM ops.outbox WHERE topic='daily.ready')<>2
 THEN RAISE EXCEPTION 'quality regression'; END IF;
END $$;
SELECT as_of,status,rule,detail,demand,net_sales,closing,reconstructed
FROM ops.run LEFT JOIN ops.issue USING(run_id) LEFT JOIN mart.daily USING(run_id) ORDER BY as_of;
ROLLBACK;
