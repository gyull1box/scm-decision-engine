# 01 · StockPulse 시스템 아키텍처

**결정 단위는 물류 거점 × SKU × 영업일 × 마감 버전이다.** 매일 구매 담당자가 다음 검토 시점까지의 결품 위험과 추가 재고 비용을 비교해 주문 수량을 확정한다. 포트폴리오의 첫 검증 질문은 같은 수요·입고 지연 경로에서 기존 정기 발주와 비교해 OTD 목표 98.5%를 지키면서 손실 비용을 낮출 수 있는가이다. 목표치는 가설이며 실측 성과는 아직 없다.

현재 구현은 원천 정규화, 마감, 품질 게이트 및 피처 SQL까지다. 아래 서비스와 처리 시간은 후속 구현 설계다.

## 처리 경계

```mermaid
flowchart LR
  subgraph S["온프렘 원천"]
    E["ERP 주문·취소·반품·발주"]
    W["WMS 수불·실사"]
    M["품목·단위·리드타임·행사"]
    X["허용 목록 이벤트 파일"]
  end
  subgraph B["배치 · Prefect worker"]
    R[("PostgreSQL raw + mdm")]
    Q["SQL 마감 및 대사"]
    I[("ops.issue 격리")]
    F[("mart.daily + features")]
    G["Great Expectations"]
    T["시계열 검증 및 재학습"]
    L[("MLflow Registry")]
    P["LightGBM 분위수 추론"]
    O["OR-Tools CP-SAT"]
    D["Evidently 및 확정 오차 평가"]
  end
  subgraph N["근실시간 · 독립 워커와 API"]
    U["분 단위 주문 급증 감시"]
    A[("alert + outbox")]
    C["LangGraph 분석·시뮬레이션"]
    H["로컬 LLM 사유서·경영진 요약"]
    V[("proposal + checkpoint")]
    API["FastAPI 조회·승인"]
    UI["Streamlit 구매 담당자"]
    FB[("feedback + outbox")]
    PO["발주 어댑터"]
  end
  E --> R
  W --> R
  M --> R
  X --> R
  R --> Q
  Q -->|실패| I
  Q -->|통과| F
  F --> G
  G -->|통과| P
  G --> T
  T --> L
  L --> P
  P --> O
  P --> D
  F --> D
  R --> U
  U --> A
  D --> A
  D -.-> T
  O --> C
  A --> C
  R -->|시점 제한 조회| C
  C --> H --> V
  V --> API
  UI <--> API
  API --> FB
  FB -->|승인된 수량| PO --> E
  FB -.->|정책 평가| T
```

## 실행 계약과 장애 처리

| KST 예시 | 실행 주체 | 입력 → 출력 | 실패 시 조치 |
|---|---|---|---|
| 06시~06시 10분 | 수집 워커 | 발생·수신 시각과 원천 통제 건수 → raw | 누락 시 5분 간격 재조회, 30분 후 담당자 알림 |
| 06시 10분 | Prefect 일 마감 | 매핑 확인 → 품목별 repeatable read → close_day → GX | 실패한 키는 ops.issue, 전체 대상 GX 실패 시 해당 배치 발행 중지 |
| 06시 20분 | 일 예측 | 통과한 run_id 집합 + 모델 버전 → 1~28일 분위수 → 발주 후보 | 모델 로드 오류 시 직전 검증 버전, 없으면 수동 검토 |
| 1분 간격 | 감시 워커 | 현재까지의 순주문과 과거 같은 요일·같은 경과 시간 비교 → 급증 알림 | 피드 지연은 데이터 장애로 분기. 신선한 재고 확인 전 주문 보류 |
| 5초 간격 | 이벤트 워커 | 미전송 outbox → 보고서·검토 대기·재개 | 재시도 후 운영 큐, 동일 키의 이중 처리 금지 |
| 매일/매주 | 평가·학습 워커 | 확정 실적, 과거 예측, 정책 이력 → 오차 분석·후보 모델 | 검증 탈락 시 기존 모델 유지 |

**트랜잭션 경계.** daily.ready는 SQL 통과 알림이다. 소비자가 GX와 최신 마감 여부를 확인하고 통과한 run_id 목록을 고정한 후 추론한다. 추가 정정이 도착하면 신규 as_of로 재마감한다. 직전 권고는 만료 처리하고 새 버전으로 발행한다. 실시간 급증은 가장 최근 유효 마감과 그 이후 수불을 함께 조회한다. 최신 마감이 BLOCKED이면 이전 잔고를 자동 사용하지 않는다.

**워크플로우 예시.** 주문 급증 → 현재 재고·미입고 PO·프로모션·외부 공지 조회 → 기존안/긴급안 비용 재계산 → 현업 사유서와 임원 요약 생성 → 검토 대기. 근거가 없으면 원인 미확인으로 표시한다. 보고서에는 기준 시각, SKU, 권고 EA, 입고 예정일, 두 정책의 결품 위험과 비용 차이, 근거 ID, 유효 기간을 포함한다. 수치가 솔버 결과와 다르면 템플릿으로 대체한다.

```mermaid
sequenceDiagram
  participant A as Agent worker
  participant DB as PostgreSQL
  participant U as UI
  participant S as FastAPI
  participant P as ERP adapter
  A->>DB: 권고 저장 후 체크포인트 및 interrupt
  U->>S: GET /proposals/{id}
  S-->>U: 근거와 버전 및 만료 시각
  U->>S: POST /proposals/{id}/decision + If-Match
  S->>DB: 잠금 후 최신 버전·재고·권한·MOQ 검증
  alt 만료 또는 다른 결정 존재
    S-->>U: 409 및 최신 상태
  else 유효
    S->>DB: feedback 및 resume 이벤트 원자적 커밋
    S-->>U: 202 및 결정 식별자
    A->>DB: 동일 thread_id로 재개
    opt 승인 또는 유효한 수정
      A->>DB: 발주 요청 outbox 기록
      P->>DB: 발송 대상 선점
      P->>P: ERP에 동일 외부 키로 발주 및 결과 대사
    end
  end
```

API는 인증된 사용자에서 actor를 정한다. APPROVE는 원 권고와 동일한 수량, EDIT는 변경 사유와 양수·박스 배수·MOQ·예산 검증, REJECT는 0을 요구한다. 수정 비용이 승인 한도를 넘으면 신규 권고로 재검토한다. DB의 proposal_id 단일 피드백 제약 외에 서비스가 run 단위 잠금으로 구버전 결정을 차단해야 한다. 동일 요청 재전송은 저장한 결과를 반환한다.

에이전트의 thread_id는 proposal_id로 고정하고 대기 노드의 첫 동작을 interrupt로 둔다. 재개 시 노드가 다시 실행되므로 발주 쓰기는 별도 노드로 분리한다. outbox 키 예시는 po/123/v2다. 워커는 FOR UPDATE SKIP LOCKED로 선점하고 운영 전 lease 만료 시각과 실패 원인 열을 추가한다. ERP 응답 유실 시 외부 키로 먼저 조회하며, 중복 방지 기능이 없는 ERP는 자동 재발송을 중지한다.

## 선택 근거와 운영 비용

| 구성 | 결정과 이유 | 한계 및 전환 조건 |
|---|---|---|
| PostgreSQL 15, SQLAlchemy, psycopg | 주문·수불·승인 FK와 트랜잭션, SQL 윈도우 집계를 같은 DB에서 검증 | 현재 마감 함수는 소형 참조 구현. 대량 재처리는 날짜 파티션·증분 MERGE·집합 집계로 교체 |
| Prefect 자체 호스팅 | Python 3.11 작업에 스케줄·실패 재시도·백필을 붙이고 UI 요청과 분리 | 운영 서버와 메타 DB가 필요하다. 초기 SQL 테스트는 psql만 사용 |
| SQL + Great Expectations | 원천 간 대사는 DB, 누락 경로와 모델 입력 계약은 GX에서 검사 | DataFrame 메모리 비용을 줄이기 위해 일자별 요약만 전송 |
| LightGBM | 전 품목 공통 모델로 요일, 지연 판매, 가격, 행사, 거점 효과를 학습. alpha별 독립 모델 | 분위수 교차를 측정하고 순서 보정 후 커버리지 재검증. 고유 범주가 많아지면 CatBoost와 동일 기간 비교 |
| OR-Tools CP-SAT | 박스 정수·최소 주문·공급사별 발주 여부를 직접 표현 | 금액은 원, 확률은 정수 가중치로 변환. 제한시간 내 FEASIBLE이면 갭 기록, 해가 없으면 수동 처리 |
| MLflow | 학습 데이터 해시·커밋·기간·오차·정책 비용을 같은 실험에 기록하고 모델 버전을 재현 | 별도 DB와 영속 아티팩트 볼륨 백업 필요. 승인된 버전만 로드 |
| Evidently | 입력과 예측 분포 변화를 열별로 추적 | 분포 변화만으로 개념 변화를 확정할 수 없다. 실제값 확정 후 조건별 잔차와 분위수 커버리지 확인 |
| LangGraph + 로컬 LLM | 장시간 승인 대기를 Postgres 체크포인트로 복구하고 두 종류의 보고서를 생성 | 지연·환각에 대비해 근거와 수치를 검증하고 CPU 환경은 템플릿 사용 |
| FastAPI + Pydantic + Streamlit | 같은 API로 권고 조회·시뮬레이션·결정을 처리하고 UI에서 직접 DB 쓰기를 차단 | 복잡한 다중 사용자 편집이 필요하면 UI만 교체 |

## 모델과 업무의 연결

- D+1~28 직접 예측에는 마감 당시 이용 가능한 피처만 넣는다. lag 1/7/28과 이동평균은 예측 원점에서 고정한다. 미확정 미래 판매량을 다음 날 입력으로 사용하지 않는다. 예측 구간보다 긴 보호기간은 별도 검토한다.
- 일별 P90의 합은 보호기간 P90과 다르다. 과거 연속 잔차 블록과 실제 발주~입고 소요일을 함께 표본 추출해 일별 재고를 전개한다. 발주 전 결품, 미입고, 이월 주문을 반영한다. 동일 경로에 정기 발주와 최적안을 각각 적용한다.
- 평균 WMAPE가 낮아도 결품 비용이 커질 수 있다. 미달 비용이 초과 비용의 9배인 단일 기간 문제에서는 P90의 비대칭 손실에 10배의 단위 비용을 곱하면 해당 재고 손실이 된다. 다기간 제약이 있는 운영안은 시뮬레이션에서 OTD, 회전율, 비용 차이를 다시 측정한다.
- 급증 초기값은 이전 8주 같은 요일 누적 주문 중앙값의 2배 이상이면서 20 EA 이상 증가로 둔다. 입력 분포는 직전 28일과 최근 7일을 비교한다. 확정 실적 기준 동일 품목군·요일 내 오차 악화가 두 창 연속 지속되면 개념 변화 후보로 등록한다. 임계값은 과거 경보 오탐률로 조정한다.
- 결정 이력은 사유별 정책 평가와 이후 시점의 피처 후보로만 사용한다. 학습 정답은 취소가 확정된 주문 코호트다. 반려·수정 수량을 수요 정답으로 쓰면 담당자 편향이 반복된다. 시간 순 백테스트에서 서비스 수준과 비용 검증을 통과한 후보만 수동 승격한다.

## 온프렘 경계

Docker Compose 내부 네트워크에 DB·워커·MLflow·로컬 추론을 두고 사용자에게는 TLS 프록시 뒤 UI/API만 공개한다. MLflow와 Prefect 관리 화면은 별도 운영자 경로로 제한한다. DB 역할을 수집·정제·읽기·승인·발주로 분리하고 Agent에는 시점 제한 조회 도구만 준다. 외부 이벤트는 승인된 파일로 반입하고 본문은 신뢰하지 않는 데이터로 취급한다. 원문 주문·개인정보·접속 키를 프롬프트와 실험 로그에서 제외한다. 폐쇄망 배포는 내부 이미지 저장소와 해시 고정 wheel 저장소를 사용한다. DB·아티팩트·체크포인트 동시 복원 후 미결 승인과 ERP 발송 키를 대사한다.

## 설계 참고 문서

[LightGBM 목적함수와 alpha](https://lightgbm.readthedocs.io/en/latest/Parameters.html) · [CP-SAT 정수 제약과 상태](https://developers.google.com/optimization/cp/cp_solver) · [LangGraph 중단 및 재개](https://docs.langchain.com/oss/python/langgraph/interrupts) · [Evidently Data Drift](https://docs.evidentlyai.com/metrics/preset_data_drift) · [MLflow 서버 설정](https://mlflow.org/docs/latest/api_reference/cli.html)
