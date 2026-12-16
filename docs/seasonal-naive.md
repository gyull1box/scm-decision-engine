# Seasonal Naive 주간 기준선

[입력 SQL](../sql/06_seasonal_naive.sql) · [모델과 지표](../src/forecasting/seasonal_naive.py) · [백테스트](../src/forecasting/backtest.py) · [pytest](../tests/test_seasonal_naive.py)

## 예측 계약

거점·SKU별로 원점 직전 7개 영업일의 요일 패턴을 28일 동안 반복한다. 마지막 완료일을 D, 예측 일차를 h라 하면 참조일은 D + h − 7 × ceil(h/7)이다. 예를 들어 1월 28일 마감 후 1월 29일, 2월 5일, 12일, 19일은 모두 1월 22일 수요를 쓴다. 원점에서 고정된 lag_7 열만 28회 복사하면 매일 같은 값이 되는 오류가 생긴다.

SQL은 mart.lightgbm_rows의 입력 전용 모드를 호출한다. 참조일의 최신 마감 버전을 원점 시각으로 제한하고, 결품 또는 차단이면 seasonal_qty를 NULL로 둔다. 실제 수요는 평가 시각에 별도로 조회해 READY이고 기말 재고가 양수이며 실사 마감인 경우만 채점한다. 예측 함수는 실제 수요를 읽지 않는다. 정답은 당일 취소 차감 기준이다.

| 우선순위 | 동작 | 감사 기록 method |
|---|---|---|
| 입력 검사 | 직전 마감 없음, 잘못된 horizon·상태, 빈 입력은 보류 | hold |
| 1 | 지난주 같은 요일의 관측 수요. 0도 유효 | seasonal_naive |
| 2 | 과거 28일 중 같은 요일 평균 | same_dow_mean |
| 3 | 최근 7일 유효 수요 평균 | mean_7 |
| 4 | 최근 28일 유효 수요 평균 | mean_28 |
| 5 | 근거가 전혀 없으면 예측값 NULL | hold |

음수·NaN·무한대·비수치 입력은 건너뛴다. COLD_START도 이용 가능한 관측치가 있으면 기준선을 제공한다. DB 연결 실패 시 보류 사유를 기록하고 종료 코드 2를 반환한다. 계산 중 오류가 있는 SQL은 예외로 드러낸다. 평가 가능한 행이 없어도 종료 코드 2를 반환한다.

## 손계산으로 지표 검산

잔차 e = 실제 수요 y − 예측 수요 p. 지표는 원점·거점·SKU·horizon의 각 행을 한 번씩 집계한다. 서로 다른 원점에서 같은 날짜를 예측하면 별개 행으로 센다.

- WMAPE = Σ|e| / Σy. 코드가 반환하는 비율에 100을 곱해 퍼센트로 표시한다. 분모가 0이면 JSON null이다. 개별 수요 0건의 초과 예측은 분자에 남긴다.
- Pinball(q) = 평균 max(q × e, (q − 1) × e). 부족 예측은 q, 과다 예측은 1 − q의 가중치를 받는다. 단위는 EA다. q=0.5의 손실은 MAE의 절반이다.
- 실제 [10, 0, 20], 예측 [8, 4, 15]이면 잔차는 [2, −4, 5]다. WMAPE는 11/30, q=0.1, 0.5, 0.9의 손실은 각각 4.3/3, 5.5/3, 6.7/3이다. pytest에서 이 값을 독립적으로 확인한다.

**세 분위수 모두 동일한 점 예측을 채점한다.** 기준선에는 별도 분위수 보정이 없으며 예측 구간과 커버리지를 제공하지 않는다. 추후 LightGBM 비교 시 동일한 원점과 평가 시각, 양쪽 모두 평가 가능한 키를 고정하고 누락·보류율도 함께 비교한다. 기준선의 COLD_START가 LightGBM 학습 대상에서 빠질 수 있다.

## 재현 방법

저장소 루트에서 실행한다. Python 가상환경을 활성화하고 PostgreSQL 접속은 pgpass 등 로컬 설정을 사용한다.

```powershell
python -m pip install -r requirements-test.txt
python -m pytest -q tests/test_seasonal_naive.py
```

PIPELINE_TEST_URL을 설정하지 않으면 DB 테스트 2건을 건너뛴다. 아래는 **별도 테스트 전용 빈 DB**에서 실행한다. 통합 테스트는 주간 수요·차단 상태를 일시 주입한 뒤 롤백한다. 이미 lightgbm_pipeline.sql을 적용한 테스트 DB가 있다면 첫 두 줄을 생략한다.

```powershell
createdb -U postgres stockpulse_pipeline
psql -X -U postgres -d stockpulse_pipeline -f tests/lightgbm_pipeline.sql
$env:DATABASE_URL='postgresql://postgres@127.0.0.1:5432/stockpulse_pipeline'
$env:PIPELINE_TEST_URL=$env:DATABASE_URL
python -m pytest -q tests/test_seasonal_naive.py
python -m src.forecasting.backtest --first 2025-01-29T06:10+09:00 --days 5 --cutoff 2025-03-02T06:10+09:00 --audit ".local/baseline-$([guid]::NewGuid()).jsonl"
```

06_seasonal_naive.sql은 Python이 매개변수를 바인딩해 실행한다. 별도 DDL 설치 과정은 없다. 원점은 입력한 UTC 오프셋 기준으로 하루씩 이동한다. JSONL은 덮어쓰기 방지를 위해 새 경로에 생성한다. 각 행에 예측 키, 참조일, 마감 버전, 실제값, 예측값, 방법, 사유, 채점 여부가 기록되고 마지막 줄은 요약이다. 보류와 정답 누락은 손실 계산에서 제외한다.

## 로컬 실행 결과

2026년 12월 16일 PostgreSQL 16.14, Python 3.12, pytest 8.4.2 환경에서 확인했다.

| 검증 | 결과 |
|---|---|
| 단위 테스트만 실행 | 25 passed, 2 skipped |
| PostgreSQL 연동 포함 | 27 passed, 0 skipped |
| 7일 반복 수요 | 28행 모두 정확, WMAPE와 세 Pinball Loss 모두 0 |
| 지난주 수요일 마감 차단 | 24행 기본 예측, 4행 같은 요일 평균으로 대체, WMAPE 0 |
| 60일 합성 수요 | 5개 원점 × 28일, 140행 중 140행 채점, 대체·보류 0행 |

60일 합성 데이터는 2025년 1월 1일부터 0~9 EA가 10일 주기로 반복된다. 1월 29일~2월 2일의 다섯 원점에서 예측한 실제 수요 합은 620 EA, 절대오차 합은 456 EA다.

| 지표 | 검산 | 실측 |
|---|---|---:|
| WMAPE | 456 / 620 | 73.5484% |
| Pinball q=0.1 | 268 / 140 | 1.914286 |
| Pinball q=0.5 | 228 / 140 | 1.628571 |
| Pinball q=0.9 | 188 / 140 | 1.342857 |

10일 주기와 주간 기준선의 차이가 커 오차가 높다. 이 결과는 합성 입력에서의 구현 검증용이다. 실제 공개 데이터 성능과 재고 비용 개선은 아직 측정하지 않았다.
