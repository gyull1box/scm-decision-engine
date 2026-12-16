# 13 · 드리프트와 발주 결정 기반 자동 재학습

## 데이터 흐름

```mermaid
flowchart LR
  F[승인 · 수정 · 반려] --> E[미처리 신호 집계]
  D[Evidently DRIFT] --> E
  E -->|조건 충족| T[과거 마감과 결정으로 LightGBM 학습]
  T --> G[기존 모델과 같은 평가 행에서 검증]
  G -->|기준 미달| K[기존 champion 유지]
  G -->|통과| P[배포 계획 저장]
  P --> M[MLflow champion 변경]
  M --> R[버전 고정 예측 저장]
  R --> D
  R --> H[발주 권고 및 현업 검토]
  H --> F
  M -->|운영자 롤백| K
```

- [이벤트 SQL](../sql/13_retrain_events.sql)은 현재 champion의 고정 URI에 연결된 최근 28일 신호 중 처리 이력이 없는 건만 읽는다. DRIFT 한 건 이상이거나, 결정이 최소 5건이고 수정과 반려의 합이 30% 이상이면 재학습한다. 승인도 분모에 포함한다. HOLD와 정상 복구된 알림은 제외한다.
- [학습 SQL](../sql/14_retrain_rows.sql)은 평가 시작 시점까지 알려진 마감별 마지막 결정 한 건을 연결한다. 기본 가중치 1.00, 승인 1.05, 수정 1.25, 반려 1.10을 세 분위수 모델에 공통으로 적용한다. 결정이 있는 과거 사례에 학습 비중을 조금 더 부여하는 초기 정책이다. 예산과 공급 제약으로 바뀐 발주량이나 반려 수량 0은 수요 정답으로 쓰지 않는다. 실제 정답은 마트의 y_demand다.
- 최근 결정은 즉시 실행 신호로 쓸 수 있다. 평가 시작 이후 결정은 이번 학습의 가중치에 들어가지 않는다. 학습 구간에 포함된 뒤 다음 실행부터 반영할 수 있다. 따라서 즉시 새 수요 패턴을 학습한다는 보장은 없다.

## 평가와 배포

검사 시각 C를 기준으로 평가 시작은 C−28일이다. 직전 180일의 예측 원점을 학습에 사용하며 정답과 피드백은 평가 시작 시각으로 동결한다. PostgreSQL REPEATABLE READ로 입력을 고정한다. 평가 첫날은 1~28일차, 둘째 날은 1~27일차, 마지막 날은 1일차를 평가한다. 거점·품목당 합계 406행이며 가까운 예측 기간의 비중이 크다. 여러 원점이 같은 실적을 공유하므로 독립 표본 406개로 해석하지 않는다.

기존 MLflow PyFunc와 후보를 같은 행에서 비교한다. 모델 입력에서 정답을 제외한다. 후보를 다시 로드하고 전 행의 출력 재현을 확인한다. MLflow 후보 run의 incumbent_*와 candidate_*에 양쪽 지표를 기록하고 evaluation 아래에 비교 요약과 행별 예측을 보관한다. validation=verified는 아티팩트 재현을 뜻하며 배포 여부는 champion 별칭으로 확인한다.

세 승격 조건을 모두 만족해야 한다.

1. 기존 WMAPE가 0보다 크고 후보가 상대적으로 1% 이상 개선된다.
2. P10·P50·P90 Pinball Loss의 산술평균이 증가하지 않는다.
3. 원시 P10~P90 구간 Coverage의 80% 목표 이탈이 15%p 이내이며 기존 대비 이탈 증가가 3%p 이하다. 별도의 Conformal 보정은 이 비교에서 제외했다.

위 임계값과 피드백 가중치는 운영 검증 전의 가정이다. WMAPE 분모 0, 평가 실적 누락, 폴백 예측 혼입, 미검증 모델, DB·MLflow 장애 시 HOLD로 종료한다. 단건 predict_registered(row, "champion")는 레지스트리 장애 시 Seasonal Naive, 과거 평균, 보류 순으로 대체한다. 일괄 예측은 전체 28개가 유효해야 저장하며 대체값을 champion 명의로 기록하지 않는다.

## 실행

기존 [MLflow](mlflow.md) 등록과 마트 구성이 선행되어야 한다. DATABASE_URL은 같은 마트와 운영 이력 DB를 가리킨다. 프로젝트 루트에서 아래처럼 실행한다. 이미 테스트 스키마에 포함된 테이블 생성은 반복하지 않는다.

```powershell
python -m pip install -r requirements-forecast.txt -r requirements-tracking.txt
psql -X -v ON_ERROR_STOP=1 -f sql/12_retrain.sql -d "$env:DATABASE_URL"
# 최초 한 번만 검증된 기존 버전 번호를 지정한다. 아래는 버전 1 예시다.
python -m src.forecasting.retrain --bootstrap 1
# 일회 검사 또는 별도 프로세스로 15분 간격 검사
python -m src.forecasting.retrain
python -m src.forecasting.retrain --watch 900
```

기본 저장소는 .local/mlflow다. 다른 저장소를 쓰면 모든 호출에 같은 --store 경로를 지정한다. 동일 DB와 단일 로컬 MLflow 저장소를 공유하는 워커를 전제로 한다. PostgreSQL 세션 advisory lock을 얻지 못하면 BUSY다. watch는 실행 종료 후 주기만큼 대기한다. 실제 운영에서는 별도 프로세스 관리자가 워커를 유지해야 한다.

```powershell
# 기존 일별 마감 작업에서 READY run 번호를 전달한다.
$output = python -m src.forecasting.retrain --forecast-run $runId | ConvertFrom-Json
if ($output.status -ne 'FORECAST') { throw 'forecast held' }
python -m src.monitoring.drift $runId $output.model_uri
# 발주 권고나 코파일럿 시작 요청에도 동일한 model_uri를 사용한다.
# 직전 배포 버전으로 수동 복귀한다.
python -m src.forecasting.retrain --rollback
```

예측은 models:/StockPulse-LightGBM/버전 형식으로 저장한다. 기존 임의 모델명으로 만든 이력은 해당 버전의 실행 신호로 간주하지 않는다. 예측 저장은 과거 마감의 동일 키를 덮어쓰지 않는다. 별칭 이동은 이후 예측에 적용되며 이미 저장한 권고나 결정은 유지한다.

[작업 이력](../sql/12_retrain.sql)은 이벤트 키와 버전, 결과를 저장한다. 승격 전 PREPARED, 롤백 전 REVERTING을 먼저 커밋한다. 별칭 변경 후 응답이 끊기면 실제 별칭은 이미 이동했을 수 있다. 다음 검사에서 이전·목표 버전을 대조하고 미완료 작업부터 복구한다. 외부에서 제3의 버전으로 교체하면 자동 덮어쓰기를 보류한다. 롤백 대상이 없거나 검증을 통과하지 못해도 임의의 최신 버전을 고르지 않는다. 롤백은 운영자가 명시적으로 실행한다.

```sql
SELECT champion,candidate,status,events,result,changed_at
FROM ops.retrain_job ORDER BY changed_at DESC LIMIT 10;
```

## 검증 방법

2026-12-16 로컬 PostgreSQL과 MLflow에서 얻은 [실측 기록](retraining-results.json)이다. 각 실험은 동일 실험 내의 두 버전끼리 비교한다. 날짜가 바뀌면서 평가 행도 바뀌므로 두 실험 사이의 수치를 직접 비교하지 않는다.

| 검사 시각 KST | 버전 | WMAPE | 평균 Pinball (EA) | 구간 Coverage | 결과 |
|---|---|---:|---:|---:|---|
| 2024-12-31 06:10 | v1 | 12.2180% | 2.1585 | 66.26% | 기존 |
| 2024-12-31 06:10 | v2 | 7.0957% | 0.9836 | 77.83% | 승격 |
| 2025-01-01 06:10 | v2 | 7.5259% | 0.9963 | 80.05% | 유지 |
| 2025-01-01 06:10 | v3 | 8.2225% | 1.3879 | 63.30% | 승격 거절 |

- 첫 실행은 드리프트 1건으로 시작했다. 후보 학습 4,662행 중 과거 승인·수정·반려 각각 28행에 가중치를 부여했다. 평가 406행으로 v2를 선택했다. 별칭 변경 직후 확인 실패를 주입하자 HOLD를 반환했다. 재시도에서 저장된 PREPARED 작업을 완료했고 v2 URI로 28일치 예측을 저장했다.
- 둘째 실행은 드리프트 없이 최근 승인 3건, 수정 1건, 반려 1건으로 시작했다. 변경·반려 비율은 40%였다. 후보 v3의 손실이 증가해 v2를 유지했다. 이후 명시적 롤백으로 v1을 복구하고 같은 이벤트가 재처리되지 않음을 확인했다. 레지스트리 연결 장애 주입 시 HOLD를 반환했고 v1은 유지됐다.
- 프로젝트 전체 pytest 168개 통과(100.01초). Evidently·Litestar 지원 중단 예정 경고와 MLflow 타입 힌트 경고가 총 11건 발생했다. 테스트용 DB와 임시 레지스트리만 사용했으며 운영 별칭은 변경하지 않았다.

비어 있는 테스트 전용 PostgreSQL DB에 CQR_TEST_URL을 지정한다. 아래 스크립트는 합성 이력을 쓰며 임시 MLflow SQLite 레지스트리를 사용한다.

```powershell
python -m pip install -r requirements-test.txt
psql -X -v ON_ERROR_STOP=1 -f tests/lightgbm_pipeline.sql -f tests/quantile_history.sql -d "$env:CQR_TEST_URL"
python -m pytest -q -s tests/test_retrain.py
```

[통합 테스트](../tests/test_retrain.py)는 기존 모델을 2024-01-29~02-09 예측 원점으로 학습해 등록한다. 2024년 합성 계절·행사 수요와 마감별 피드백을 사용한다. 드리프트 경로는 검출된 형식의 DB 이벤트를 주입한다. Evidently 자체의 신호 검증은 [별도 드리프트 실험](drift.md)에서 확인할 수 있다. 이 비교에는 학습 기간과 가중치가 모두 달라져 피드백만의 기여도를 분리할 수 없다.
승격 거절, 과거 마감 예측 차단 및 중복 저장 방지 검증을 강화한 뒤 재학습 테스트 9개가 모두 통과했다(37.24초, MLflow 경고 1건).
