# P10~P90 예측 구간 보정 실험

[구간 보정 모델](../src/forecasting/conformal.py) · [시점 분할 및 MLflow 기록](../src/forecasting/calibrate.py) · [pytest](../tests/test_conformal.py)

## 판정

단일 거점·품목의 주말/행사 효과가 포함된 [366일 합성 데이터](../tests/quantile_history.sql)로 측정했다. 목표 포함률 80%를 넘겼으나 구간 폭과 하단 손실이 증가했다. 자동 발주 정책으로 승격하지 않았다.

| 동일한 784개 예측 | LightGBM 원본 | 보정 후 | 변화 |
|---|---:|---:|---:|
| 실제 수요 포함 건수 | 575 | 675 | +100 |
| Coverage | 73.34% | 86.10% | +12.76%p |
| 평균 구간 폭 (EA) | 10.9475 | 12.1659 | +1.2184 |
| 하단 Pinball (q=0.1) | 0.66093 | 0.68766 | +0.02673 |
| 중앙 Pinball (q=0.5) | 1.85540 | 1.85540 | 0 |
| 상단 Pinball (q=0.9) | 0.75340 | 0.73447 | −0.01893 |

상·하단이 각각 정확히 90·10 분위수가 된다는 보장은 없다. 보정 후 실제 수요가 하한보다 작은 경우 30건, 상한보다 큰 경우 79건이었다. 28개 예측 일차 중 28일차만 목표에 못 미쳤다(22/28, 78.57%). 각 일차 표본이 28건이라 1건에 3.57%p씩 변한다. 평가 원점이 겹쳐 대상 영업일은 55개이며 독립 표본 784개로 해석하지 않는다.

## 정보 시점

모든 시각은 KST 06시 10분이다. 동일 PostgreSQL 읽기 전용 REPEATABLE READ 트랜잭션에서 [학습 SQL](../sql/07_training.sql)을 두 번 사용한다. 각 구간의 첫 대상일과 직전 구간의 마지막 정답일이 겹치면 중단한다.

| 구간 | 예측 원점 | 정답 조회 상한 | 행 수 |
|---|---|---|---:|
| 학습 | 2024-01-29~07-31 | 08-01 | 4,802 |
| 구간 보정 | 08-01~10-31 | 11-01 | 2,198 |
| 평가 | 11-01~11-28 | 12-31 | 784 |

8월 1일 시점까지 확보된 정답으로 LightGBM 세 개를 한 번 학습한다. 보정과 평가에는 가중치를 고정하고 예측 원점별 입력만 갱신한다. 보정 표본은 1일차 92개에서 28일차 65개까지다. 11월 1일 시점에 미확정인 미래 정답은 제외했다. 이전 [LightGBM 실험](quantile-backtest.md)의 65.31%는 10월까지 학습한 다른 모델이므로 이번 개선폭 계산에 사용하지 않았다.

## 보정 원리와 실패 처리

[Romano, Patterson, Candès의 Conformalized Quantile Regression](https://arxiv.org/pdf/1905.03222)을 바탕으로, 수요의 음수 하한과 원래 구간이 좁아지는 것을 막는 변형을 사용했다. 시계열은 교환 가능성 가정을 만족하지 않을 수 있어 80%는 실측으로 확인할 목표다.

1. 각 거점·SKU·예측 일차별로 유효한 LightGBM 예측만 모은다. 보정 점수는 max(0, P10 − 실제, 실제 − P90)이다.
2. 점수를 정렬한 뒤 1부터 센 ceil((n+1) × 0.8)번째 값을 δ로 선택한다. 선형 보간을 사용하지 않는다.
3. 보정 구간은 [max(0, P10 − δ), P90 + δ]이며 P50은 고정한다. 평가 데이터로 δ를 조정하지 않는다.
4. Coverage는 양 끝을 포함한 실측 수요 비율, 평균 폭은 상한에서 하한을 뺀 값의 평균이다. Pinball은 e = 실측 − 예측일 때 max(q·e, (q−1)·e)의 평균이다.
5. 보정 표본 28개 미만, 프로필 누락·오류는 원본 구간과 uncalibrated 사유를 반환한다. 28은 이 프로젝트의 초기 운영 기준이다. 원본 모델 장애는 Seasonal Naive → 과거 평균 → 보류로 처리한다. 대체 행은 두 점수에서 동시에 제외한다. 이번 평가에서 대체 행은 0건이었다.
6. DB 장애나 비교 가능한 행이 없으면 hold와 종료 코드 2를 반환한다. MLflow 기록 실패는 로컬 파일을 유지하고 pending 상태와 종료 코드 3을 반환한다.

## 재현

저장소 루트에서 가상환경을 활성화한다. 새 테스트 DB가 필요하며, 두 SQL을 이미 적용했다면 생성과 적재를 생략한다.

```powershell
python -m pip install -r requirements-test.txt
createdb -U postgres stockpulse_cqr
$env:DATABASE_URL='postgresql://postgres@127.0.0.1:5432/stockpulse_cqr'
psql -X $env:DATABASE_URL -f tests/lightgbm_pipeline.sql
psql -X $env:DATABASE_URL -f tests/quantile_history.sql
$env:PIPELINE_TEST_URL=$env:DATABASE_URL
$env:CQR_TEST_URL=$env:DATABASE_URL
python -m pytest -q tests
$out = ".local/cqr-$([guid]::NewGuid())"
python -m src.forecasting.calibrate --start 2024-01-29T06:10+09:00 --calibration 2024-08-01T06:10+09:00 --first 2024-11-01T06:10+09:00 --days 28 --cutoff 2024-12-31T06:10+09:00 --out $out
```

metrics.json에 집계값과 학습 조건, horizons.json에 일차별 결과, audit.jsonl에 동일 키의 보정 전후 예측과 처리 사유가 남는다. profile.json 및 p10.txt, p50.txt, p90.txt는 동일 실행 단위로 보관한다. CalibratedModel.load에 해당 디렉터리를 넘기면 프로필과 모델을 같이 읽는다. 재로딩 후 전체 평가 행의 결과를 대조한다.

## MLflow 및 검증 이력

로컬 [StockPulse 실험 저장소](mlflow.md)에 before와 after를 별도 실행으로 기록했다. 동일 batch 태그로 비교하고 phase 태그로 구분한다. 각 모델 파일과 평가 결과를 저장하고 after에는 profile.json도 포함한다. 두 실행의 지표를 다시 읽어 로컬 값과 일치하는지 확인했다. 모델 레지스트리의 기존 버전은 변경하지 않았다.

| 이름 | 2026-12-16 로컬 실행 ID |
|---|---|
| LightGBM-CQR-before | 780e134c9360482f898b16ca011ce86a |
| LightGBM-CQR-after | cf8c779394594acabc4b9ac5aab072db |

```powershell
python -m src.forecasting.calibrate --retry --out $out
```

재시도 시 기존 두 실행 ID를 그대로 재사용했다. PostgreSQL 16.14, Python 3.12, MLflow 3.10.1에서 pytest 70건 통과(신규 14건), 기존 MLflow PyFunc 자동 시그니처 경고 1건을 확인했다. 보정 순위, 결측·장애 대체, 표본 격리, 시간 누출, 지표 손계산, 원본 재로딩 및 장기 통합 실험을 검증했다.
