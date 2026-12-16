# 구매 담당자 발주 검토 API

[FastAPI](../src/api/main.py) · [업무 규칙](../src/api/approval.py) · [PostgreSQL 변경](../sql/08_approval.sql) · [pytest](../tests/test_approval.py)

## API 계약

| 경로 | 권한 | 내용 |
|---|---|---|
| POST /proposals | planner | 마감 ID와 모델 URI를 받아 서버에서 최적 수량을 계산하고 새 버전 저장 |
| GET /proposals | 두 역할 | 최신 ID 순 권고와 결정 이력. run_id, limit(기본 50, 최대 100), before_id 지원 |
| GET /proposals/{id} | 두 역할 | 원 권고, 산출 근거, 상태, 최종 수량, 담당자, 결정 시각과 사유 |
| POST /proposals/{id}/decision | approver | 승인·수정 확정·반려 중 한 건을 기록 |

인증은 환경 변수 SCM_API_USERS의 토큰과 연결된 actor 및 role을 사용한다. 클라이언트 본문에 actor를 보내면 422다. 같은 actor의 자기 승인은 차단한다. 토큰은 최소 24자로 설정한다. 로컬 시연용 정적 인증이며 운영 배포 시에는 사내 SSO, 거점별 접근 제어, TLS와 비밀 관리가 필요하다.

두 POST 요청은 UUID 형식 Idempotency-Key가 필요하다. 한 업무 요청의 재시도에는 같은 키와 같은 본문을 사용한다. 결정 API에는 조회한 version 값을 큰따옴표로 감싼 If-Match 헤더도 필요하다. 생성은 201, 결정은 200을 반환한다. 같은 생성 요청을 재전송하면 동일한 ID의 현재 상태를 반환한다.

| action | 본문 예시 | 처리 |
|---|---|---|
| APPROVE | `{"action":"APPROVE","reason":"재고와 입고 일정 확인"}` | 원래 권고 수량으로 확정 |
| EDIT | `{"action":"EDIT","final_ea":120,"reason":"추가 행사 물량 반영"}` | 변경 수량을 최종 확정하고 발주 대기 등록 |
| REJECT | `{"action":"REJECT","reason":"공급사 납기 재협의"}` | 최종 수량 0, 발주 대기 미생성 |

한 버전에는 최종 결정이 하나만 존재한다. EDIT는 임시 저장이 아니다. 반려 후에는 새 생성 키로 다음 버전을 만들 수 있다. 기존 권고와 모든 버전의 결정은 그대로 조회된다.

## 입력, 잠금과 복구

1. 추천 요청에는 run_id, model_uri, 선택적 fallback_uri만 허용한다. 최신 READY 마감과 일별 예측 11개를 사용한다. URI는 ops.forecast에 있는 모델 식별자다. 외부 URL을 열거나 사용자 지정 모델을 실행하지 않는다. 예측 적재는 별도 배치의 책임이며, 이 단계의 테스트는 전용 SQL 예제를 사용한다.
2. ops.order_inputs는 마감 재고에 발주별 미입고를 더하고 고객 주문별 취소·출고 후 잔량을 뺀다. 마스터에서 포장, MOQ, 단가, 공급사를 조회한다. 현재 솔버의 2~4일 조달 가정에 맞춰 기준 리드타임 3일과 양수 정수 원 단가만 허용한다. 예산은 회당 30만원이다.
3. 생성 및 결정 트랜잭션은 마감 함수와 동일한 거점·SKU advisory lock을 사용한다. READ COMMITTED에서 잠금을 획득한 후 최신 상태를 재조회한다. 동일 DB에 쓰는 다른 배치도 변경 시 같은 잠금 규약을 지켜야 한다. 승인·수정 시 재고위치, 마스터, 예측을 재대조한다. 마감 이후 신규 수불은 정규화된 투영에 반영된 범위에서만 감지한다.
4. 결정 시 ops.feedback의 proposal_id 기본 키와 request_key 유일 제약이 중복 기록을 막는다. 승인·수정은 같은 트랜잭션에서 ops.outbox에 po.requested를 넣는다. 키는 po/{site}/{sku}/{영업일}이다. 하루 한 번의 정규 발주를 가정해 같은 날 재마감 후에도 두 번째 발주를 차단한다. 별도 긴급 발주나 분할 발주가 필요하면 업무 키 확장이 필요하다.
5. 발주 대기 저장 실패 시 결정도 롤백한다. 응답 유실 시 동일 키로 재시도한다. ERP 송신 워커는 아직 없으며 API 성공은 내부 결정과 발주 대기 저장을 의미한다. 별도 ERP 쓰기나 이메일 발송은 수행하지 않는다.

| 상황 | 동작 |
|---|---|
| 예측 누락·오류 | 지정된 대체 모델로 한 번 재계산, report에 사용 모델과 대체 여부 기록 |
| 예측 부족, 솔버 실패·제약 오류 | HOLD 저장, 승인과 수량 변경 차단 |
| 정상 권고량 0 | NO_ORDER 저장, 양수 발주 전환 차단 |
| 교체된 버전, 만료, 마감 차단, 결정 충돌, 입력 변경 | 409, 최신 권고를 다시 조회 |
| 인증 실패 / 권한 부족 / 대상 없음 | 401 / 403 / 404 |
| 잘못된 수량, 누락 헤더, 빈 사유 | 422 |
| 인증 설정 누락, DB 장애·잠금 시간 초과 | 503, DB 장애는 동일 키로 재시도 |

유효기간은 생성 후 24시간과 다음 거점 마감 중 더 이른 시점까지다. 미결 상태는 ops.proposal_history 뷰가 시점 및 버전으로 계산한다. 별도 강제 만료 배치는 없다.

## 로컬 실행

기존 StockPulse DB에는 08_approval.sql만 한 번 적용한다. 아래 예시는 **빈 데모 DB**를 새로 준비하는 절차다. 저장소 루트에서 가상환경을 먼저 활성화한다.

```powershell
python -m pip install -r requirements-api.txt
createdb -U postgres stockpulse_demo
$env:DATABASE_URL='postgresql://postgres@127.0.0.1:5432/stockpulse_demo'
psql -X -v ON_ERROR_STOP=1 $env:DATABASE_URL -f sql/01_schema.sql -f sql/08_approval.sql -f tests/approval_demo.sql
$planner = [guid]::NewGuid().ToString('N')
$buyer = [guid]::NewGuid().ToString('N')
$env:SCM_API_USERS = @{ $planner = @{actor='batch';role='planner'}; $buyer = @{actor='buyer';role='approver'} } | ConvertTo-Json -Compress
$planner
$buyer
python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

[Swagger UI](http://127.0.0.1:8000/docs)에서 Authorize로 planner 토큰을 설정한다. SQL이 출력한 demo_run_id를 run_id에 사용한다. 순수 빈 DB라면 아래 요청의 1과 같다. 헤더용 UUID는 PowerShell에서 [guid]::NewGuid()로 각각 생성할 수 있다.

```json
{"run_id":1,"model_uri":"demo-cqr"}
```

응답에서 id와 version을 확인하고 approver 토큰으로 전환한다. 새 Idempotency-Key와 If-Match 값 `"1"`을 입력하고 앞 표에서 한 가지 결정을 선택한다. 시연용 토큰은 로그나 Git에 보관하지 않는다.

## 검증

```powershell
python -m pip install -r requirements-test.txt
createdb -U postgres stockpulse_api_test
$env:API_TEST_URL='postgresql://postgres@127.0.0.1:5432/stockpulse_api_test'
psql -X -v ON_ERROR_STOP=1 $env:API_TEST_URL -f sql/01_schema.sql -f sql/08_approval.sql
python -m pytest -q -s tests/test_approval.py
```

API_TEST_URL은 전용 테스트 DB에만 설정한다. 테스트는 임의 거점과 SKU로 실제 데이터를 커밋한다. 전체 테스트에는 [기존 예측 테스트 DB](conformal.md)의 PIPELINE_TEST_URL과 CQR_TEST_URL도 필요하다.

```sql
SELECT p.id,p.version,p.qty_ea,p.action,p.final_ea,p.actor,p.reason,p.decided_at,
       o.key,o.topic
FROM ops.proposal_history p
LEFT JOIN ops.outbox o ON o.topic='po.requested' AND o.payload->>'proposal_id'=p.id::text
ORDER BY p.id DESC;
```

## 2026년 12월 16일 로컬 검증 결과

PostgreSQL 16.14, Python 3.12, FastAPI 0.168.1에서 전체 115건이 48.28초에 통과했다. 신규 22건은 단위·요청 검증 11건과 PostgreSQL 연동 11건이다. 기존 MLflow PyFunc 자동 시그니처 경고 1건이 남았다.

| 시나리오 | 결과 |
|---|---|
| 초기 재고 40, 일별 P10/50/90이 8/10/14인 11일 입력 | OR-Tools가 84 EA 권고 |
| 승인·수정·반려 각각 별도 권고 사용 | 원본 84 유지, 최종 수량은 각각 84·120·0 |
| 서로 다른 키로 같은 권고 동시 승인 8회 | 200 한 건, 409 일곱 건, 결정 1건, 발주 대기 1건 |
| 같은 키로 같은 승인 동시 재시도 4회 | 동일한 200 응답 4개, 결정과 발주 대기 각 1건 |
| 피드백 INSERT 후 outbox 저장 전 DB 예외 주입 | 둘 다 0건으로 롤백, 동일 키 재시도 성공 |
| 예측 변경·미입고 변경·마감 차단·구버전·만료 | 409, 기존 권고로 발주 금지 |
| 대체 예측·솔버 오류·재고 충분 | 대체 모델 명시, HOLD 및 NO_ORDER 승인 차단 |

테스트 DB에서 직접 집계한 결과 승인 6건, 수정 1건, 반려 1건과 po.requested 7건을 확인했다. 별도 빈 데모 DB와 Uvicorn에서도 루프백 HTTP 요청으로 생성한 권고 1번(PENDING, 84 EA)을 구매 담당자가 120 EA로 수정 확정하고 GET으로 원본과 최종 수량을 다시 확인했다. 검증용 서버는 종료했다.
