# LightGBM 학습용 Feature Mart v1

[함수 구현](../sql/05_lightgbm.sql) · [회귀 검증](../tests/lightgbm.sql) · [원천부터 학습 행까지](../tests/lightgbm_pipeline.sql)

## 설치 및 조회

기존 01~04 스키마가 있는 DB에는 아래 파일만 적용한다. 함수는 기존 mart.features와 별개이며 원천 데이터를 변경하지 않는다.

```powershell
psql -X -v ON_ERROR_STOP=1 -U postgres -d stockpulse -f sql/05_lightgbm.sql
```

한 행의 키는 (origin_at, site, sku, horizon)이다. 첫 인자는 입력 정보를 동결할 시각, 둘째는 정답을 확인할 시각, 셋째는 최대 예측 일수다. 둘째 인자를 생략하면 등록된 모든 경로에 대해 정답이 NULL인 추론 행을 반환한다. 아래 예시는 통합 테스트 DB에서 실행할 수 있다.

```sql
SELECT site,sku,anchor_day,target_day,horizon,lag_1,mean_7,history_status
FROM mart.lightgbm_rows('2025-01-29 06:10+09')
ORDER BY site,sku,horizon;
```

거점의 현지 마감 시각이 06시라면 1월 29일 06시 10분의 마지막 완료 영업일은 1월 28일이다. horizon=1은 1월 29일, 28은 2월 25일이다. 첫 예측은 이미 10분이 경과한 당일 전체의 수요다. 해당 10분의 주문은 피처에 포함하지 않는다.

## 학습 추출 예시

```sql
SELECT f.origin_at,f.target_day,f.site,f.sku,f.horizon,
       f.target_dow,f.target_month,f.weekend,f.promo_discount,
       f.lag_1,f.lag_7,f.lag_28,f.mean_7,f.mean_28,f.std_28,f.same_dow_mean,
       f.valid_7,f.valid_28,f.censored_28,f.missing_28,f.y_demand
FROM generate_series(0,4) AS g(n)
CROSS JOIN LATERAL mart.lightgbm_rows(
  (date '2025-01-29'+g.n+time '06:10') AT TIME ZONE 'Asia/Seoul',
  '2025-03-02 06:10+09',28
) AS f
ORDER BY f.origin_at,f.site,f.sku,f.horizon;
```

- 분할과 추적에는 origin_at, target_day, anchor_day, anchor_run_id, label_run_id를 사용한다. 모델 행렬에서 이 열과 정답 y_demand를 제외한다. site와 sku는 범주형으로 취급한다.
- 학습과 검증은 시간 순으로 나눈다. 각 fold의 학습용 p_label_as_of를 검증 시작 시각 이하로 두고 검증 대상일과 겹치는 학습 정답을 제거한다. 검증 정답은 이후 별도 시각에 조회한다.
- lag_1/7/28은 첫 대상일 기준 1/7/28일 전 값이다. 모든 horizon의 이력은 같은 시점에 고정된다. 달력 날짜를 사용하므로 누락일이 있어도 다른 날짜로 밀리지 않는다.
- mean_7/28, std_28은 최근 7/28일 유효 수요의 평균과 28일 표본 표준편차다. same_dow_mean은 지난 28일 중 대상 요일과 같은 날의 평균이다. 재고 0일과 누락일은 제외하고 실제 판매 0은 포함한다. 표본 부족 시 NULL을 유지한다.
- 프로모션은 원점까지 알려진 대상일 행사 중 최대 할인율을 사용한다. 할인율은 0~1 비율이다. 변경 이력이 없는 현재 마스터는 고정된 것으로 가정한다.
- stock_ea와 stock_reconstructed는 발주 판단과 진단에 제공한다. 합성 재고가 정책과 수요를 왜곡할 수 있어 위 학습 입력에서는 제외했다.

## 데이터 부족 시 처리

| history_status | 의미 | 학습 및 추론 처리 |
|---|---|---|
| NO_CLOSE | 직전 마감 누락 또는 최신 버전 차단 | 학습 제외, 추론 보류 |
| COLD_START | 직전 마감은 있으나 28일 중 유효일 7개 미만 | 학습 제외, 추후 기준선 또는 수동 검토 |
| PARTIAL | 유효일 7~27개 | 결측 유지, 유효일 수와 함께 사용 |
| COMPLETE | 28일 모두 유효 | 학습 후보 |

열린 날짜 구간에서 누락·차단·결품은 별도 집계한다. valid_28 + censored_28 + missing_28 = 28이다. 이력에 복원 마감이 있어도 양수 재고면 관측 수요에 포함한다. 학습 정답은 더 엄격하게 최신 READY 실사 마감 중 재고가 양수인 날만 허용한다.

**정답의 범위**는 해당 영업일 내 주문에서 당일 취소를 뺀 mart.daily.demand다. 이후 일자 취소까지 반영한 확정 코호트와는 차이가 있다. 입수 당시 값으로 버전 관리되지 않는 mart.order_cohort를 과거 시점에 조인하면 미래 정보가 들어갈 수 있어 제외했다. 이 버전의 테스트는 데이터 계약을 검증하며 모델 성능을 평가하지 않는다.

## 검증 방법과 실제 결과

각 스크립트는 별도 빈 DB에 설치부터 수행한다. 아래 DB 이름이 이미 있으면 새 이름을 사용한다.

```powershell
createdb -U postgres stockpulse_regression
psql -X -U postgres -d stockpulse_regression -f tests/verify.sql
createdb -U postgres stockpulse_pipeline
psql -X -U postgres -d stockpulse_pipeline -f tests/lightgbm_pipeline.sql
```

2026년 12월 16일 로컬 PostgreSQL 16.14에서 두 스크립트 모두 종료 코드 0을 확인했다.

| 검증 | 실측 결과 |
|---|---|
| 두 SKU × 28일 추론 | 56행, 키 중복 0, 정답 노출 0 |
| 과거 입력 재조회 | 뒤늦은 마감 정정 후 양방향 EXCEPT ALL 차이 0행 |
| 2월 1~28일 수요 1~28 | lag 28/22/1, 평균 25/14.5, 표준편차 8.226, 토요일 평균 11.5 |
| 06시 10분 기준 행사 10%, 20%, 이후 90% | 당시 20% 적용, 06시 12분 재조회 시 90% |
| 결품 1일 및 차단 1일 | 유효 26일, lag_7 NULL, PARTIAL |
| 정답 후보 5일 | 결품·복원·차단 제외 후 2행, 실제 수요 0과 33 보존 |
| 잘못된 horizon 0·29·NULL 및 동일한 입력/정답 기준 시각 | SQLSTATE 22023 확인 |
| 60일 합성 원천 → ERP/WMS → 마감 → 학습 | 5개 원점 × 28일 = 140행, 원천 수량 불일치 0, 수요 0인 행 13개 |

60일 통합 테스트는 한 거점·품목의 결정적 합성 데이터다. 전체 공개 데이터의 처리량이나 실서비스 예측 성능은 측정하지 않았다. 원점별 SQL 호출을 반복하므로 대량 학습은 별도 성능 측정과 증분 저장 설계가 필요하다.
