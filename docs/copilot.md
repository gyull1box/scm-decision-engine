# SCM 코파일럿 운영 및 재현

[그래프](../src/agent/workflow.py) · [수요 SQL](../sql/10_surge.sql) · [시뮬레이션·보고서](../src/agent/analysis.py) · [pytest](../tests/test_copilot.py)

## 실행 흐름

```mermaid
flowchart TD
  A["POST /copilot"] --> B["마감 검증과 급증 탐지"]
  B -->|정상| N["NORMAL"]
  B -->|이력 부족| I["INSUFFICIENT_HISTORY"]
  B -->|급증| C["재고·미납·행사 분석과 CP-SAT 권고"]
  C --> D["무발주·일반·긴급 비교"]
  D --> E["현업 사유서와 경영진 보고"]
  E -->|유효 권고| W["interrupt / PostgreSQL 체크포인트"]
  E -->|검토 불가| H["HOLD 또는 NO_ORDER"]
  W --> F["기존 승인 API에서 결정 확정"]
  F --> G["피드백과 발주 대기 트랜잭션 커밋"]
  G --> R["Command로 재개 후 DB 결정 재조회"]
  R --> Z["APPROVE / EDIT / REJECT"]
```

- 탐지는 API로 요청한 최신 일 마감이 기준이다. 56일간 동일 요일의 최신 마감 버전 중 READY, 재고 양수, 실사 마감만 표본으로 쓴다. 최소 4개 표본을 요구한다. 현재 수요가 중앙값의 2배 이상이고 20 EA 이상 증가해야 SURGE다. 실시간 스트리밍과 정기 자동 호출은 후속 연동 대상이다.
- 마감 as_of까지 알려진 당일 행사와 외부 이벤트만 조회한다. evidence에 ID, 할인율, 외부 이벤트 요약이 남는다. 행사가 원인으로 확정됐다고 표현하지 않는다. 이벤트 본문과 토큰을 언어 모델에 보내지 않는다.
- 기존 [승인 서비스](approval-api.md)가 발주량과 제약을 검증한다. 미입고와 미납을 반영해 권고를 산출한다. 날짜가 확정되지 않은 미입고는 별도의 11일 부하 시험에서 제외한다.
- 일별 P50 경로와 일별 P90 경로에 대해 무발주, 3일 후 입고, 2일 후 입고를 비교한다. 매일 시작에 입고 후 수요를 차감하고 미납을 이월한다. 운영비는 일말 재고 유지비와 미납 지연비, 발주 고정비, 긴급 할증의 합이다. 매입 예정액은 별도 표시한다. 특정 분위수 경로를 고정한 가정 실험이며 누적 수요 분위수나 실제 매출을 의미하지 않는다.
- 경영진 요약은 P90 경로의 긴급 비용과 일반 비용을 비교한다. 긴급 납기가 유리해도 실제 운송 방식 변경은 별도 협의가 필요하다. 기존 결정 API는 발주 수량만 확정한다.
- 기본 한국어 보고서는 계산값과 참조 ID를 서식에 채운다. 선택적으로 SCM_OLLAMA_MODEL 환경 변수를 지정하면 127.0.0.1:11434의 로컬 모델이 적용 가능한 검토 항목 중 하나를 선택한다. 응답은 허용된 문구로만 변환한다. 장애·타임아웃·응답 오류는 template_fallback으로 기록한다. 모델이 수량을 변경하거나 발주를 실행할 수 없다.

## API와 장애 복구

| 요청 | 역할 | 동작 |
|---|---|---|
| POST /copilot | planner | 기존 권고 생성 본문과 Idempotency-Key(UUID)를 사용한다. 키가 thread_id다 |
| GET /copilot/{thread_id} | 인증 사용자 | DB 체크포인트의 마지막 상태, 근거, 권고, 보고서, 결정 조회 |
| POST /proposals/{id}/decision | approver | 새 결정 키와 If-Match로 승인·수정·반려 후 해당 그래프 자동 재개 |
| POST /copilot/{thread_id}/resume | 인증 사용자 | 본문 없이 이미 저장된 결정을 재조회해 재개. 미결 상태는 409 |

**시작과 중단.** ops.copilot_case는 요청자, 입력, 마감, 권고와 thread_id를 연결한다. LangGraph PostgresSaver가 노드별 상태를 영속화한다. 그래프 호출 중에는 스레드 단위 세션 잠금을 사용하며 interrupt 후 연결을 닫는다. 사람이 검토하는 동안 DB 트랜잭션이나 연결을 잡아 두지 않는다. 동일 작업의 재시도에는 같은 키를 사용한다. 같은 키로 다른 입력을 보내면 409다. 새로운 키는 새 검토 요청으로 취급하며 기존 권고를 대체할 수 있다.

**재개와 정합성.** interrupt 앞에는 쓰기 작업이 없다. 기존 승인 API가 ops.feedback과 승인·수정의 po.requested 이벤트를 커밋한 뒤 그래프를 재개한다. 그래프는 발주 이벤트를 다시 만들지 않는다. 재개 시 입력 본문으로 결정을 지정할 수 없으며 저장된 결정을 읽는다. 수정 후의 최종 수량은 decision.final_ea에 남고 보고서는 원 권고 시점의 산출 근거를 보존한다. 만료 또는 대체된 요청은 수동 재개 시 EXPIRED 또는 SUPERSEDED로 종료한다.

**장애.** 이력이 부족하거나 급증이 없으면 권고를 만들지 않는다. 예측 누락은 요청의 fallback_uri가 있으면 기존 대체 경로를 사용한다. 유효한 구간이 없거나 솔버가 실패하면 HOLD이고, 발주가 불필요하면 NO_ORDER다. 체크포인트 장애 시 결정은 자동 취소하지 않는다. 결정 응답에 RESUME_PENDING이 있으면 복구 후 같은 스레드로 resume을 호출한다. 시작 단계의 장애는 원래 키와 본문으로 POST /copilot을 재시도한다. 운영 전에는 대기 상태를 주기적으로 대사할 워커가 필요하다.

## 실행

저장소 루트에서 가상환경을 활성화한다. 아래는 새 데모 DB 기준이다. 기존 08까지 적용한 DB에는 09만 적용하고 --setup을 실행한다. 10_surge.sql은 psycopg 매개변수 쿼리로 서버가 실행한다.

```powershell
python -m pip install -r requirements-api.txt
createdb -U postgres stockpulse_agent
$env:DATABASE_URL='postgresql://postgres@127.0.0.1:5432/stockpulse_agent'
psql -X -v ON_ERROR_STOP=1 $env:DATABASE_URL -f sql/01_schema.sql -f sql/08_approval.sql -f sql/09_copilot.sql -f tests/copilot_demo.sql
python -m src.agent.workflow --setup
```

[승인 API 문서](approval-api.md)의 SCM_API_USERS 설정 후 같은 셸에서 서버를 시작한다.

```powershell
python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

[Swagger UI](http://127.0.0.1:8000/docs)에서 planner로 인증한다. POST /copilot에 새 UUID와 아래 본문을 넣는다. run_id는 SQL이 반환한 copilot_run_id로 맞춘다.

```json
{"run_id":1,"model_uri":"demo-cqr"}
```

WAITING 응답에서 thread_id, proposal.id, proposal.version을 확인한다. approver로 바꾸고 기존 결정 API에 별도 UUID와 If-Match 값 `"1"`을 넣는다. GET /copilot/{thread_id}로 재개 결과를 확인한다.

```json
{"action":"APPROVE","reason":"수요 증가 및 입고 일정 검토 완료"}
```

## 실제 시연과 검증

2026년 12월 16일 로컬 PostgreSQL 16.14, Python 3.12, LangGraph 1.3.3, langgraph-checkpoint-postgres 3.3.0에서 합성 데이터를 사용했다. 동일 요일 8회 중앙값 20 EA에서 70 EA로 3.5배 증가했다. 행사 launch-902(20%), 외부 이벤트 festival-902, 현재고 10 EA, 미입고·미납 0 EA를 조회했다. 권고 348 EA, 안전재고 51 EA, 매입 예정액 174,000원이었다.

| 시나리오 | P50 최대 미납 / 운영비 | P90 최대 미납 / 운영비 |
|---|---:|---:|
| 무발주 | 320 EA / 187,000원 | 485 EA / 286,000원 |
| 일반 3일 | 80 EA / 18,128원 | 137 EA / 53,684원 |
| 긴급 2일 | 50 EA / 80,264원 | 137 EA / 111,230원 |

경영진 보고는 긴급 전환 시 57,546원 증가를 표시하고 일반 납기를 권했다. 실제 Ollama 서버는 사용하지 않았다. 서식 기반 보고서는 실제로 생성했고 선택형 모델 호출은 모의 응답으로 검증했다.

별도 ASGI 시연에서 첫 Python 프로세스가 대기 상태를 저장하고 종료했다. 두 번째 프로세스는 PostgreSQL에서 동일한 보고서와 권고를 복원하고 348 EA를 승인했다. DB 집계는 체크포인트 7건, 급증 알림·권고·결정·발주 대기 각각 1건이었다. ERP 외부 송신은 수행하지 않았다.

전용 테스트 DB에 01, 08, 09를 적용하고 API_TEST_URL을 지정한다. pytest에서 setup을 실행한다. 전체 테스트에는 [기존 예측 검증 DB](conformal.md)도 필요하다.

```powershell
python -m pip install -r requirements-test.txt
$env:API_TEST_URL=$env:DATABASE_URL
python -m pytest -q tests/test_copilot.py
python -m pytest -q tests
```

전체 134건 통과, 기존 PyFunc 타입 힌트 경고 1건. 신규 19건은 감지 경계, 비용 손계산, 외부 모델 오류, 시점 제한, 승인·수정·반려, 중복 시작과 재개, 만료, 예측 부재 및 결정 커밋 이후 장애 복구를 포함한다.
