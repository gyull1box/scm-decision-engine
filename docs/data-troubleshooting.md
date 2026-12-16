# 02 · 데이터 모델과 결함 재현

## 원천과 합성 경계

[Store Item Demand의 train.csv](https://www.kaggle.com/competitions/demand-forecasting-kernels-only/data)에서 date, store, item, sales 네 열을 순서대로 받는다. 판매량만 관측된 데이터에서 실제 미충족 주문과 리드타임을 알아낼 수 없다. 따라서 이 단계의 목표는 판매 수량 보존과 데이터 오류 검출이다. 합성된 납기와 비용을 실제 기업 개선 실적으로 해석하지 않는다.

| 원천 | 정규화 규칙 | 데이터의 의미 |
|---|---|---|
| store, item | mdm.site, product, route | 예제는 store=1, item=1 한 쌍. 매장을 재고 거점으로 간주 |
| sales = S | ERP 주문 S+C, 취소 C, WMS 출고 S | 판매가 있는 날 중 일자가 5의 배수면 C=1, 나머지는 0. 0건 주문 행은 만들지 않음 |
| 합성 반품 R | ERP RETURN과 WMS RESTOCK 분리 | 판매일 중 일자가 7의 배수면 R=1. 반품은 판매 시점 수요와 분리 |
| 합성 수불 | 기초 100 + 입고 S−R − 출고 S + 재입고 R = 기말 100 | 실제 발주 정책 평가에는 사용 금지. 미래 판매를 사용해 대사용 입고를 만들었기 때문 |
| 합성 마스터 | 12 EA/BOX, MOQ 12, 매입 500원, 판매 800원, 기준 3일 | 발주일은 영업일 시작 2~4일 전. 첫 14일 뒤 7일간 행사 플래그만 생성 |

## ERD

```mermaid
erDiagram
  SITE ||--o{ SITE_ALIAS : maps
  SITE ||--o{ ROUTE : stocks
  PRODUCT ||--o{ ROUTE : supplied
  PRODUCT ||--|{ UNIT_MAP : converts
  ROUTE ||--o{ PROMOTION : discounts
  SITE ||--o{ EXTERNAL_EVENT : affected
  ROUTE ||--o{ PURCHASE : orders
  ROUTE ||--o{ SALES_LINE : sells
  SALES_LINE ||--o{ ADJUSTMENT : adjusts
  SALES_LINE o|--o{ MOVEMENT : ships
  PURCHASE o|--o{ MOVEMENT : receives
  ROUTE ||--o{ MOVEMENT : moves
  ROUTE ||--o{ SNAPSHOT : counts
  ROUTE ||--o{ RUN : closes
  RUN ||--o{ ISSUE : blocks
  RUN ||--o| DAILY : yields
  DAILY ||--o{ FORECAST : predicts
  DAILY ||--o{ ALERT : signals
  DAILY ||--o{ PROPOSAL : recommends
  PROPOSAL ||--o| FEEDBACK : decides
  ROUTE {
    int site PK
    int sku PK
    int lead_days
    text supplier
  }
  SALES_LINE {
    text line_id PK
    timestamptz ordered_at
    timestamptz promised
    bigint qty_ea
    numeric price_ea
  }
  MOVEMENT {
    text event_id PK
    text line_id FK
    text po_line FK
    text kind
    bigint qty_ea
  }
  RUN {
    bigint run_id PK
    date day
    timestamptz as_of
    text status
  }
  DAILY {
    bigint run_id PK
    bigint demand
    bigint closing
    boolean reconstructed
  }
```

위 그림은 정규화 이후의 논리 관계다. [DDL](../sql/01_schema.sql)에서 raw는 불량 입력을 보존하기 위해 업무 FK를 의도적으로 생략했다. raw.inbox는 외부 창고 코드를 보존하고 raw.event는 내부 키로 변환된 원천 버전 이력이다. raw.manifest는 별도 원천 통제 파일이다. ops.outbox는 여러 도메인에서 공유하는 전달 큐다.

### 시점과 키 계약

- 원천 식별자는 (source,event_id,rev)다. 같은 이벤트의 거점과 SKU는 불변이며 정정은 rev를 늘린다. 수신 시각은 서버 부여, 과거로 소급 변경하지 않는다. 같은 키에 다른 내용이 오면 수집기에서 거부해야 한다.
- 매 영업일은 거점 현지 06시부터 다음 날 06시 직전까지다. 스냅샷은 경계 시각의 이동 **직전** 잔고다. 발생 시각으로 귀속일을 결정하고 수신 시각으로 당시 알 수 있었던 최신 버전을 선택한다. 다음 날 06시 이동은 다음 영업일에 포함된다.
- (site,sku,day,as_of)는 한 번 계산하면 고정한다. 재시도 시 동일한 run_id를 반환한다. 정정은 새 as_of가 필요하다. 당일 여러 실행 중 마지막 실행이 실패하면 features에서 이전 성공 건도 제외한다.
- ERP/WMS 정규 테이블은 최신 성공 마감의 조회용 투영이다. 시점 복원은 raw와 ops.run 기준으로 한다. 예제에서는 단위·가격 마스터를 고정했다. 운영 전 valid_from/to 및 known_at 이력을 추가하고 학습 시점의 유효 버전을 고정한다.

## 다섯 가지 결함과 판정

| 결함군 | 주입 방법 | 탐지·복원 및 실패 정책 |
|---|---|---|
| 1. 코드·단위 불일치 | WH-1, WH-01, WH-X 혼합. 입고 2 BX | 두 별칭은 site=1. WH-X는 raw.unmapped에 보존. 미등록 BX를 격리하고 정정 rev=2의 BOX만 24 EA로 환산 |
| 2. 기준 시각 역전 | 05시 59분 재입고가 06시 15분 도착, 06시 정각에 별도 99 EA 입고 | 06시 12분에는 원천 통제 3건 중 2건만 확인돼 차단. 06시 20분 재마감에는 지연분만 포함 |
| 3. 취소·반품 누락과 수량 오입력 | 주문 10, 취소 2, 출고 8, 반품 1. 취소를 3으로 정정하거나 일 주문 1,000 입력 | 수요 8, 순판매 7. 취소+출고가 주문을 넘으면 LINE_BALANCE. 음수·NULL은 UNIT_OR_VALUE. 과거 28일 중 최소 7일 관측 후 평균의 10배 이상이면서 평균+6σ 초과 시 격리. σ 하한 1 EA |
| 4. 누락 및 잔고 충돌 | 기말 누락 → 28로 잘못 수신 → 27로 정정 | 기초와 원천 건수가 정상일 때만 10+24−8+1=27 복원. 기초 누락·중복 스냅샷·음수 잔고·실사 불일치는 차단 |
| 5. 결품으로 가려진 수요 | 판매 2, 마감 재고 0, 지난 두 동일 요일 수요 10 | 과거 56일 동일 요일의 비결품 수요 평균과 관측값 중 큰 값 10을 별도 제공. 표본 2개 미만이면 추정 NULL. 실제 판매량 2는 보존 |

급증은 진짜 행사일 수도 있다. 이상치로 격리된 행은 현업이 프로모션과 원주문을 대조한 뒤 재수집하거나 검토한다. 현재 자동 통과 예외는 없다. 기말 0은 결품 가능성의 대리 지표다. 장중 일시 결품은 수불 누적잔고와 판매 가능 시간으로 개선한다. 추정량은 민감도 실험용이며 평가 정답에서 제외한다.

### 재현 쿼리

[마감 함수](../sql/02_close.sql)는 원주문과 조정을 줄 단위로 검증한 뒤 집계한다. 취소 2건과 출고 3건을 직접 조인해 6행이 되는 오류를 피한다. raw.resolve_sites 호출 후 아래 첫 쿼리가 0건인지 수집 단계에서 확인한다. 미매핑은 마감 함수가 직접 판정할 수 없으므로 원천별 배치를 보류한다.

```sql
CALL raw.resolve_sites();
SELECT source,code,count(*) FROM raw.unmapped GROUP BY source,code;

SELECT r.day,r.as_of,r.status,i.rule,i.detail,d.demand,d.net_sales,d.closing
FROM ops.run r LEFT JOIN ops.issue i USING(run_id)
LEFT JOIN mart.daily d USING(run_id)
WHERE r.site=1 AND r.sku=1 ORDER BY r.as_of;

SELECT * FROM mart.features('2017-01-08 06:10+09')
WHERE site=1 AND sku=1 ORDER BY day;
```

**당일 집계와 확정 레이블.** 예측 입력 demand는 해당 영업일 내 주문에서 같은 날 발생한 취소만 뺀 값이다. 이후 영업일 취소는 최신 투영의 mart.order_cohort에서 원주문에 귀속한다. net_sales는 당일 demand에서 그날 반품을 뺀 분석 수량이며 회계 매출이 아니다. 미래 취소를 과거 피처에 덮어쓰지 않는다. 실제 학습 전 취소 확정 기간과 코호트 버전을 저장해야 한다.

**검증 범위.** [quality.sql](../tests/quality.sql)은 지연·수량·정정·멱등성을, [seed.sql](../tests/seed.sql)은 판매 보존과 실제 0건을, [edge.sql](../tests/edge.sql)은 코드 매핑·검열 수요·이상치를 확인한다. [GX 검사](../src/data_quality/check.py)는 요청 일자의 모든 활성 경로를 기준으로 최신 실행이 READY인지, 수요·재고가 음수가 아닌지, 주문 차감 잔차가 0인지 확인한다. [GX DataFrame 검증 문서](https://docs.greatexpectations.io/docs/core/connect_to_data/dataframes/)에 따른 인메모리 검증이며 실행 결과는 CI 로그에서 확인한다.

### 운영 전 보강할 사항

1. 현재 함수는 한 쌍의 전체 이력을 매번 읽고 정규화 투영을 교체한다. 먼저 EXPLAIN (ANALYZE, BUFFERS)로 원천 스캔과 정렬을 확인하고 거점·일자별 증분 집계 및 변경 주문 재계산으로 확장한다. 대량 백필에는 현재 함수를 반복 실행하지 않는다.
2. 원천 통제 수는 스냅샷 제외, 정정 중복 제외 기준이다. 건수 일치만으로 상쇄 누락을 검출할 수 없어 운영에서는 원천 키 해시와 수량 합도 대사한다. 임의 날짜 건너뛰기 전에 이전 영업일의 완결 여부를 확인한다.
3. WMS OUT은 출고다. 고객 인도 기준 OTD에는 배송 완료 이벤트가 추가로 필요하다. 발주와 수불의 거점·품목 일치, 분할 입고와 미입고 잔량, 출고 후 반품의 시간 순서까지 운영 검증 범위에 추가한다.
