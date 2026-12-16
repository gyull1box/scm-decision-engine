# 11 · 발주 의사결정 대시보드

## 실행

저장소 루트에서 가상환경을 활성화한다. 기존 [코파일럿 API](copilot.md)를 사용하면 Streamlit 쪽에는 아래 명령만 필요하다. 접속 후 담당자별 approver 또는 planner 토큰을 입력한다.

```powershell
python -m pip install -r requirements-dashboard.txt
$env:SCM_API_URL = "http://127.0.0.1:8000"
python -m streamlit run dashboard/app.py --server.address 127.0.0.1
```

기본 주소는 http://127.0.0.1:8501 이다. 공유 환경에는 사용자별 토큰과 TLS를 사용한다. SCM_DASHBOARD_TOKEN을 설정하면 모든 세션이 같은 계정으로 처리되므로 1인 로컬 시연에만 사용한다. Streamlit에 DB 접속 정보나 전체 토큰 목록을 전달하지 않는다.

### 합성 시연을 처음부터 재현하기

PostgreSQL 16의 빈 전용 DB에 접속하는 DATABASE_URL을 설정한다. 아래 예시는 PowerShell에서 저장소 루트와 활성화한 가상환경을 사용한다. 테스트용 사용자와 토큰은 매번 생성한다.

```powershell
python -m pip install -r requirements-api.txt -r requirements-dashboard.txt
psql -X "$env:DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/01_schema.sql -f sql/08_approval.sql -f sql/09_copilot.sql -f tests/dashboard_demo.sql
python -m src.agent.workflow --setup
$env:SCM_API_URL = "http://127.0.0.1:8000"
$env:SCM_DEMO_PLANNER = [guid]::NewGuid().ToString("N")
$env:SCM_DASHBOARD_TOKEN = [guid]::NewGuid().ToString("N")
$env:SCM_API_USERS = @{
  $env:SCM_DEMO_PLANNER = @{actor="batch"; role="planner"}
  $env:SCM_DASHBOARD_TOKEN = @{actor="buyer"; role="approver"}
} | ConvertTo-Json -Compress
$server = Start-Process -WindowStyle Hidden -FilePath (Get-Command python).Source -ArgumentList "-m uvicorn src.api.main:app --host 127.0.0.1 --port 8000" -PassThru
```

API 기동 후 같은 셸에서 실행한다. 8000 포트가 이 데모 전용인지 확인한다. 시드 스크립트는 네 품목의 권고를 한 번씩 생성한다.

```powershell
Invoke-RestMethod "$env:SCM_API_URL/openapi.json" -NoProxy | Select-Object openapi
python tests/dashboard_seed.py
Remove-Item Env:DATABASE_URL,Env:SCM_API_USERS,Env:SCM_DEMO_PLANNER
python -m streamlit run dashboard/app.py --server.address 127.0.0.1
# 시연 종료 후 Ctrl+C를 누르고 이 데모 서버만 종료
if (!$server.HasExited) { taskkill /PID $server.Id /T /F }
Remove-Item Env:SCM_DASHBOARD_TOKEN
```

## 조회와 처리 기준

- 발주 검토와 급증 알림은 `GET /dashboard?proposal_id=...`를 공유한다. PostgreSQL 읽기 전용 REPEATABLE READ로 전체 상태별 수, 대기 우선 최신 권고 100건, 최근 급증 30건을 조회한다. 사용자 조작이나 새로고침 때 갱신된다.
- 실적은 권고 마감 시각까지 일자별 마지막 실행을 고르고 READY가 아니면 차트를 비운다. 이후 11일은 권고 당시 저장한 P10·P50·P90을 사용한다. 예측이 없으면 구간을 그리지 않는다.
- 코파일럿은 `GET /copilot/{thread_id}`로 원 권고 기준 사유서, 경영진 보고, 무발주·일반·긴급 시나리오를 조회한다. 결정 저장 후 그래프만 실패하면 대기 상태에서 저장된 결정으로 재개한다.
- 결정은 `POST /proposals/{id}/decision`에 If-Match와 Idempotency-Key를 보낸다. 같은 세션에서 직전 요청과 권고·버전·행위·사유·수량이 같으면 키를 재사용한다. 권한, 자기 승인, 만료, 입력 변경, 발주 제약의 최종 검증은 API가 담당한다. 충돌 시 새로고침하고 이력을 확인한다. 이력은 `GET /proposals`에서 권고 번호순으로 50건씩 조회한다.
- 연결 실패 시 해당 세션의 마지막 조회를 읽기 전용으로 보여준다. 최초 연결 실패나 인증 거부 시 표시할 권고가 없으며 토큰 교체 시 이전 조회를 폐기한다. 정책 파일 누락·오류는 503으로 표시한다.

## 실제 검증 · 2026-12-16

Windows 내장 브라우저 1280×720에서 Streamlit → FastAPI → PostgreSQL과 LangGraph를 연결했다. 거점 903에서 급증 4건을 확인했다. SKU 104는 동일 요일 중앙값 24 EA, 마감 수요 73 EA, 현재고 13 EA, 안전재고 46 EA였다. 차트 세로축 잘림을 수정한 뒤 재조회했다. SKU 101 보고서의 P90 최대 미납은 무발주 523 EA, 일반 186 EA, 긴급 127 EA였다.

| 권고 | 처리 | 권고 → 확정 EA | 화면과 DB 대조 |
|---|---|---|---|
| #4 | 승인 | 432 → 432 | buyer, 수량 및 납기 확인 |
| #3 | 수정 확정 | 420 → 480 | buyer, 프로모션 추가 물량 반영 |
| #2 | 반려 | 408 → 0 | buyer, 기존 입고 일정을 재확인 |
| #1 | 검토 대기 | 396 → 미정 | 담당자 없음 |

대기 4건에서 1건으로 감소했다. 아래 쿼리로 결정 3건과 발주 요청 이벤트 2건을 확인했다. 외부 ERP 전송은 수행하지 않았다.

```sql
SELECT id,state,qty_ea,final_ea,actor FROM ops.proposal_history ORDER BY id;
SELECT topic,count(*) FROM ops.outbox GROUP BY topic;
```

정책 비교 화면의 `GET /dashboard/policies`는 [기존 합성 시뮬레이션](replenishment-results.json)을 읽는다. API의 SCM_POLICY_FILE로 동일 형식의 28일 결과를 지정할 수 있다. 81개 리드타임 경로 평균이며 OTD는 당일 전량 공급 비율이다. 총비용에는 공통 매출원가가 포함되며 누적 막대에는 운영비만 표시한다.

| 정책 | OTD | 28일 회전율 | 총비용 |
|---|---:|---:|---:|
| 정기 | 91.67% | 7.395회 | 706,678원 |
| 보정 전 | 96.43% | 7.338회 | 700,264원 |
| 보정 후 | 96.43% | 7.338회 | 700,264원 |

정기 대비 6,414원 절감과 회전율 소폭 하락을 함께 확인할 수 있다. 이 표에서는 보정의 추가 절감 효과가 없다. 실운영 납기·원가 측정에는 ERP 납품 실적과 비용 원장이 추가로 필요하다.

### pytest

환경변수 API_TEST_URL은 시연 DB와 별개인 빈 테스트 DB를 지정한다. 전체 테스트용 PIPELINE_TEST_URL에는 또 다른 빈 DB를 지정한다.

```powershell
python -m pip install -r requirements-test.txt
psql -X "$env:API_TEST_URL" -v ON_ERROR_STOP=1 -f tests/verify.sql
python -m pytest -q tests/test_dashboard.py
# 전체 회귀는 위 개별 테스트 대신 새 테스트 DB에서 실행
psql -X "$env:PIPELINE_TEST_URL" -v ON_ERROR_STOP=1 -f tests/lightgbm_pipeline.sql -f tests/quantile_history.sql
$env:CQR_TEST_URL = $env:PIPELINE_TEST_URL
python -m pytest -q tests
```

대시보드 17개 통과(17.72초). Streamlit AppTest에서 HTTP 전송을 FastAPI ASGI로 연결하고 PostgreSQL 저장과 그래프 재개를 검증했다. 잘못된 수정 수량, 재시도 키, 응답 형식, 인증 실패, 장애 시 쓰기 차단도 검증했다. 전체 151개 통과(87.83초), 기존 MLflow predict 타입 힌트 경고 1건. API_TEST_URL이 없으면 PostgreSQL 연동 테스트가 건너뛰어진다.
