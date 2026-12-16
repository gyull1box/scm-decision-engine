# MLflow 실험 추적 및 모델 레지스트리

[등록 및 복구 코드](../src/forecasting/tracking.py) · [PyFunc 추론](../src/forecasting/serving.py) · [검증 코드](../tests/test_tracking.py)

## 저장 구조

하나의 비교 결과에서 StockPulse 실험 아래 두 실행을 만든다. 두 실행은 audit.jsonl, metrics.json과 세 모델 파일의 SHA-256으로 계산한 batch 태그를 공유한다. 같은 출력 디렉터리로 순차 재시도하면 해당 버전을 다시 검증한다. 경로를 포함한 보고서가 달라지면 새 실험으로 취급한다. 단일 쓰기 프로세스를 가정하므로 동시 등록 작업은 직렬화한다.

| 항목 | Seasonal Naive | LightGBM |
|---|---|---|
| 레지스트리 이름 | StockPulse-SeasonalNaive | StockPulse-LightGBM |
| 파라미터 | 주기 7일, 대체 순서 | 목적함수, alpha, 학습률, 라운드, 잎 수, 시드, 피처, 대체 모델 |
| 아티팩트 | 학습 가중치가 없는 주간 규칙을 담은 PyFunc | P10·P50·P90 원본 모델과 교차 보정·대체 처리를 담은 PyFunc |
| 고유 지표 | point_hit_rate | interval_coverage, crossings |

두 실행 모두 시작 시각, 평가 원점, 정답 기준 시각, horizon, 학습 행 수를 기록한다. WMAPE는 비율, pinball_p10/p50/p90은 EA 단위다. 실제 수요 합이 0이면 WMAPE를 생략한다. 공통 지표 prediction_coverage는 전체 요청 중 대체 경로를 포함해 유효한 수량을 반환한 비율이다. fallback_rows에는 보류 건도 포함된다. 비교 점수에는 두 모델이 모두 유효하고 LightGBM이 자체 예측을 반환한 paired 행만 포함한다.

점 예측만 있는 기준선에서 P10과 P90을 모두 점 예측으로 두면 구간 폭이 0이다. 이때 실제 수요가 일치하는 비율은 point_hit_rate로 기록한다. LightGBM의 interval_coverage는 P10 ≤ 실제 수요 ≤ P90의 비율이다. 두 지표는 해석이 다르다.

## 실행

저장소 루트에서 Python 가상환경을 활성화한다. 테스트 데이터와 데이터베이스를 만드는 과정은 [분위수 백테스트](quantile-backtest.md)를 따른다. 기존 60일 테스트 DB에 장기 데이터가 없다면 tests/quantile_history.sql을 한 번 추가한다.

```powershell
python -m pip install -r requirements-test.txt
$env:DATABASE_URL='postgresql://postgres@127.0.0.1:5432/stockpulse_compare'
$env:PIPELINE_TEST_URL=$env:DATABASE_URL
python -m pytest -q tests
$out = ".local/tracked-$([guid]::NewGuid())"
python -m src.forecasting.compare --start 2024-01-29T06:10+09:00 --first 2024-11-01T06:10+09:00 --days 28 --cutoff 2024-12-31T06:10+09:00 --out $out --track
Get-Content "$out/tracking.json"
```

단기 실험은 start를 2025-01-08T06:10+09:00, first를 2025-01-29T06:10+09:00, days를 5, cutoff를 2025-03-02T06:10+09:00로 바꾸고 새 출력 경로를 지정한다.

```powershell
mlflow server --backend-store-uri sqlite:///.local/mlflow/mlflow.db --host 127.0.0.1 --port 5000 --workers 1
```

[로컬 UI](http://127.0.0.1:5000)에서 Experiments → StockPulse의 같은 batch 두 실행을 비교하고 Models에서 버전과 연결된 실행을 확인한다. 서버를 띄우지 않아도 CLI는 로컬 DB를 직접 사용한다. 메타데이터는 .local/mlflow/mlflow.db, 파일은 .local/mlflow/artifacts 아래 저장한다. 파일 경로가 절대 URI이므로 함께 백업하고 복구할 때 경로를 유지한다. 이 구성은 단일 호스트용이다. 운영 전 MLflow 서버와 공유 저장소로 이전하고 접근 제어를 적용한다.

## 실패와 재시도

- compare는 모델과 평가 파일을 먼저 저장한다. 채점할 수 없다면 종료 코드 2로 중단한다. --track을 생략하면 등록 없이 로컬 결과만 생성한다.
- MLflow 오류 시 tracking.json에 pending, 오류 종류, 이미 검증된 버전이 남고 종료 코드 3을 반환한다. 원본 파일을 유지한 채 아래 명령으로 재시도한다. 현재 버전의 settings가 포함된 metrics.json이 필요하다.
- 등록 전에 로컬 PyFunc를 다시 읽고 등록 후 models:/이름/버전으로 다시 읽는다. 모든 행의 예측값과 처리 방법을 감사 파일과 대조한 후에만 validation=verified 태그를 단다. 이것은 직렬화와 재현성 검사다. 운영 승인과는 분리하며 자동 승격하지 않는다.
- predict_registered는 명시된 LightGBM 버전의 검증 상태를 확인한다. 미검증·누락·접속 실패 시 로컬 주간 기준선과 과거 평균을 차례로 사용한다. 근거가 없으면 hold를 반환한다. 입력은 SQL의 dict_row여야 한다. 이 함수는 단건 확인용으로 호출마다 모델을 읽는다.

```powershell
python -m src.forecasting.tracking --out $out
```

```python
from src.forecasting.tracking import predict_registered
# row는 sql/06_seasonal_naive.sql의 결과 한 행이다.
prediction = predict_registered(row, model_version=2)
```

평가 아티팩트에 행 단위 수요와 재고 관련 정보가 포함된다. 현재 예제는 합성 데이터만 사용한다. PyFunc는 CloudPickle을 사용하므로 신뢰할 수 있는 로컬 모델만 읽는다.

## 실제 로컬 검증

2026년 12월 16일 PostgreSQL 16.14, Python 3.12, MLflow 3.10.1에서 확인했다. 등록 모델 두 개, 모델별 버전 두 개, FINISHED 실행 네 개다. 아래 버전과 실행 ID 앞 8자리는 최초 검증 저장소 기준이다.

| 데이터 | 버전 | 모델 | 실행 ID | WMAPE | P10 / P50 / P90 Pinball | 예측 가능 | 일치 또는 포함 |
|---|---|---|---|---:|---|---:|---:|
| 단기 140행 | 1 | Seasonal Naive | 4e94a420 | 73.55% | 1.9143 / 1.6286 / 1.3429 | 100% | 0.00% 일치 |
| 단기 140행 | 1 | LightGBM | fc458884 | 61.72% | 0.6329 / 1.3666 / 0.5274 | 100% | 55.00% 포함 |
| 장기 784행 | 2 | Seasonal Naive | 9fee71ea | 22.07% | 5.7287 / 5.2353 / 4.7420 | 100% | 5.23% 일치 |
| 장기 784행 | 2 | LightGBM | 7dd86bb7 | 8.28% | 0.7513 / 1.9634 / 0.8164 | 100% | 65.31% 포함 |

모델별 924행을 재로딩해 예측값과 적용 경로가 일치했다. 전체 pytest 56건이 통과했고, PyFunc 자동 시그니처 추론용 타입 힌트 관련 경고가 1건 있었다. 신규 7건은 지표 검산, 유효 표본 부재, 파일 누락, 레지스트리 장애, 미검증 버전, 로컬 파일 보존, 부분 등록 후 재시도를 포함한다. 임시 저장소에서 두 번째 모델만 실패시킨 뒤 재시도해 두 실행과 두 버전만 생성되는 것을 확인했다. 장기 구간 포함률은 명목 80%에 미달하므로 안전재고에 사용하기 전에 별도 보정이 필요하다.
