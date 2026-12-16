# 12 · 드리프트 모니터링

## 언제 실행하는가

일별 마감이 READY가 된 뒤 배치에서 마감 ID와 **버전이 고정된 모델 URI**를 전달한다. 로컬 CLI와 planner 권한의 FastAPI 중 한 경로를 사용한다. 스케줄러나 자동 재학습은 포함하지 않는다. 알림은 다음 Streamlit 조회나 새로고침에 표시된다.

```powershell
python -m pip install -r requirements-api.txt -r requirements-dashboard.txt
python -m pip check
# DATABASE_URL이 설정된 배치 셸
python -m src.monitoring.drift $runId $modelUri
# 대안으로 API 호출
$body = @{run_id=[int64]$runId; model_uri=$modelUri} | ConvertTo-Json
Invoke-RestMethod "$env:SCM_API_URL/monitor/drift" -Method Post -ContentType application/json -Headers @{Authorization="Bearer $env:SCM_DEMO_PLANNER"} -Body $body
```

Evidently 0.7.20의 Plotly 제약에 맞춰 대시보드 의존성을 5.24.1로 변경했다. 기존 ops.alert의 (run_id,kind) 유일 키를 사용해 별도 마이그레이션은 없다.

## 판정과 실패 처리

1. [SQL](../sql/11_drift.sql)은 같은 거점·품목에서 기준일 D까지 D−55…D−28과 D−27…D를 비교한다. 마감 시점 이후 수정본은 제외하고 일별 최신본 선택 후 BLOCKED, 재구성 재고, 재고 0을 제외한다. 전일 마감 재고는 독립적으로 비교한다. 잔차는 전일 마감의 같은 모델 D+1 P50과 확정 실적을 짝지어 실제 수요에서 P50을 뺀다. 예측 테이블에 생성 시각이 없어 운영 시 마감별 원본 예측을 보존해야 한다.
2. [검사기](../src/monitoring/drift.py)는 필드별 각 구간에서 유효 표본 21개 이상을 요구한다. Evidently ValueDrift의 양표본 KS 검정에서 p < 0.005인 재고 변화는 DATA로 분류한다. 잔차는 같은 조건에 더해 MAE 증가가 max(1 EA, 이전 MAE의 25%) 이상이면 CONCEPT로 분류한다. 이 신호는 개념 변화의 간접 증거다. 행사, 데이터 품질, 모델 교체로도 잔차가 변할 수 있다. 시계열 의존성과 이산값 때문에 p값은 검토 기준으로 사용하고 운영 임계값은 품목별 과거 오경보율로 조정한다.
3. 표본 부족이나 Evidently 오류는 해당 필드 판정을 보류한다. 다른 필드에서 신호가 있으면 DRIFT와 보류 사유를 함께 전달한다. 신호 없이 보류 사유만 있으면 HOLD, 모두 정상이면 NORMAL이다. 마감이 유효하지 않으면 409, DB 장애 시 API는 503을 반환한다.
4. [LangGraph](../src/agent/drift.py)가 신호를 분류해 수동 점검 의견을 작성한다. 실패하면 정적 수동 검토 안내를 저장한다. 발주 권고 생성·교체, 승인 및 모델 승격은 수행하지 않는다. 기존 수요 급증 승인 그래프와 독립적으로 실행된다.
5. 마감과 모델별로 DRIFT:모델명 한 건을 갱신한다. 동일 결과는 중복 저장하지 않는다. 재검사에서 HOLD가 발생해도 기존 검출을 유지하고, 정상 복구 시 같은 마감 알림을 숨긴다. 다른 마감의 알림은 이력으로 남긴다. GET /dashboard의 drift에 최근 30건을 제공한다. 발주 검토의 전체 배너, 드리프트 메뉴, 해당 마감·모델의 코파일럿 화면에서 확인한다.

## 주입 재현과 실제 결과

[대시보드 시연](dashboard.md)의 전용 빈 DB에 네 권고를 생성한 후 DATABASE_URL이 설정된 별도 셸에서 실행한다. 아래 SQL은 실적을 이용해 오차를 인위적으로 설정하고 과거 재고를 바꾸므로 **합성 데모 DB에서만 한 번 실행한다**. 모델 성능 평가에 사용하지 않는다.

```powershell
psql -X -f tests/drift_demo.sql -d "$env:DATABASE_URL"
$ids = psql -X -At -c "SELECT run_id FROM ops.run WHERE site=903 AND day=(SELECT max(day) FROM ops.run WHERE site=903) ORDER BY sku" -d "$env:DATABASE_URL"
foreach ($id in $ids) { python -m src.monitoring.drift $id CQR-v1 }
```

2026-12-16 로컬 PostgreSQL 데모에서 과거 재고 224건과 D+1 예측 224건을 구성했다. 주입 전에는 예측 이력이 부족해 네 건 모두 잔차 판정이 보류됐다.

| SKU | 평균 재고 EA | MAE EA | 검출 결과 |
|---|---:|---:|---|
| 101 | 103 → 103 | 0 → 0 | 정상 |
| 102 | 103 → 103 | 0 → 12 | 개념 변화 의심 |
| 103 | 103 → 183 | 0 → 0 | 데이터 변화 |
| 104 | 103 → 183 | 0 → 12 | 두 신호 |

세 건 모두 LangGraph 의견이 생성됐다. 브라우저에서 배너 3건 및 SKU 104 두 지표의 p값 2.61×10⁻¹⁶, 구간별 표본 28개, 검토 의견을 확인했다. 극단적인 합성 변화에 대한 기능 검증이며 실환경 탐지율은 측정하지 않았다.

## 테스트

별도의 빈 PostgreSQL DB를 API_TEST_URL로 지정한다.

```powershell
python -m pip install -r requirements-test.txt
psql -X -v ON_ERROR_STOP=1 -f tests/verify.sql -d "$env:API_TEST_URL"
python -m pytest -q tests/test_drift.py tests/test_dashboard.py
```

[pytest](../tests/test_drift.py)는 정상과 각 주입 조합, 빈 입력·결측·엔진 장애, 부분 검출, 접근 제어, 중복 실행, 자동 발주 차단, LangGraph 장애, Streamlit AppTest와 정상 복구를 검증한다. FastAPI와 실제 PostgreSQL을 연결하며 API_TEST_URL 미설정 시 DB 통합 검사가 생략된다. 전체 회귀는 [CI](../.github/workflows/quality.yml)의 분리된 DB 설정을 사용했다. 전체 159개 통과, 116.19초, 경고 11건.
정상 복구 조건과 메뉴 너비 조정 후 드리프트·대시보드 25개를 재실행해 모두 통과했다(48.22초). Evidently·Litestar 지원 중단 예정 경고 10건이 있었고 전체 회귀에서는 MLflow 타입 힌트 경고 1건도 발생했다.
