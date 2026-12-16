# StockPulse · SCM 수요 예측 및 발주 의사결정

[![StockPulse CI/CD](https://github.com/gyull1box/scm-decision-engine/actions/workflows/quality.yml/badge.svg?branch=main)](https://github.com/gyull1box/scm-decision-engine/actions/workflows/quality.yml)

수요 급증 시 얼마를 발주해야 납기를 지키면서 보관비와 지연 비용을 줄일 수 있을까? StockPulse는 ERP 주문과 WMS 수불을 같은 영업일 기준으로 대사하고, 예측 시점에 알 수 있던 정보만으로 발주량을 계산한다. 담당자는 권고 근거를 검토한 후 승인·수정·반려할 수 있다.

## Streamlit 발주 체험

**권고 확인 → 결정 선택 → 결과 확인** 순서로 세 가지 구매 결정을 연습할 수 있다. [통합 데모](#데모-실행)를 기동하고 [발주 체험 화면](http://127.0.0.1:58501)을 연다. 첫 사례에서는 행사 일정이 확정된 콜드브루의 발주량을 검토한다.

![콜드브루 권고 312개와 매입 예정액 156,000원을 검토하는 Streamlit 발주 체험 화면](docs/streamlit-start.jpg)

현재고 38개에 미입고 24개를 더하고 미납 6개를 빼면 재고 포지션은 56개다. 목표 재고 365개까지 309개가 필요하다. OR-Tools는 부족·보관·발주 비용과 12개 단위 포장 조건을 고려해 **26상자, 312개**를 권고했다.

| 상황 | 연습할 결정 | 권고 → 확정 | 매입 예정액 | 원안 대비 |
|---|---|---:|---:|---:|
| 콜드브루 주말 행사 확정 | 일정과 재고를 확인하고 승인 | 312 → 312개 | 156,000원 | 0원 |
| 그래놀라 추가 진열 요청 | 한 상자 추가 후 수정 확정 | 144 → 156개 | 78,000원 | +6,000원 |
| 아몬드 밀크 공급 중지 | 반려 사유 기록 후 대체 공급처 검토 | 204 → 0개 | 0원 | −102,000원 |

반려로 줄어든 매입 예정액은 비용 절감 실적에 포함하지 않는다. 대체 공급처의 매입비와 납기 지연 위험을 따로 검토해야 한다.

![승인·수정·반려 이력과 안전재고 도움말을 펼친 실제 Streamlit 화면](docs/streamlit-results.jpg)

지표 카드의 ⓘ를 누르면 해석 방법이 펼쳐진다. **처음부터**를 누르면 체험 기록만 초기화된다. 체험 모드는 합성 수요와 예시 예측 구간을 사용하고 결과를 현재 세션에만 보관한다. 스위치를 끄면 FastAPI에 결정을 저장하는 업무 모드로 전환된다. [사용법과 실행 환경](docs/dashboard.md)

### 검증 결과

| 검증 범위 | 확인한 결과 |
|---|---|
| 발주 체험 도입 시점의 PostgreSQL 포함 로컬 pytest | 204개 통과, 실패·건너뜀 0개, 경고 11개 |
| [체험 전용 테스트](tests/test_workshop.py) · 전체 테스트에 포함 | 4개 통과. 초기화, 수량·사유 검증, 중복 차단, 솔버 장애 시 보류, API 호출 격리 확인 |
| 로컬 브라우저와 DB | 세 결정을 완료하고 초기화한 뒤 업무 피드백 0건, 발주 요청 0건, 검토 대기 4건 유지 |

[GitHub Actions 실행 기록](https://github.com/gyull1box/scm-decision-engine/actions/workflows/quality.yml?query=branch%3Amain)에서 커밋별 결과를 확인할 수 있다. [브라우저 테스트](ci/workshop.py)는 실제 Compose 화면에서 세 결정을 실행하고 초기화를 검증한다. 실행 결과의 `streamlit-screens`에는 시작·완료 화면, `quality-evidence`에는 pytest와 모델 평가 자료가 14일간 남는다.

## 실험 결과와 해석

합성 데이터로 재현한 결과다. 비용은 28일 시뮬레이션 기준이며 실제 기업의 절감 실적이 아니다.

| 비교 | 기준 | 적용 후 |
|---|---:|---:|
| [Seasonal Naive → LightGBM WMAPE](docs/quantile-backtest.md) · 28개 기준일 × 28일 | 22.07% | 8.28% |
| [P10–P90 보정 전 → 후](docs/conformal.md) · 포함률 / 평균 폭 | 73.34% / 10.95 | 86.10% / 12.17 |
| [정기 → 최적화 발주](docs/replenishment.md) · 납기 준수율 | 91.67% | 96.43% |
| 같은 81개 리드타임 경로의 총비용 | 706,678원 | 700,264원 |
| 기간 재고 회전율 | 7.395회 | 7.338회 |

지연을 줄여 총비용을 6,414원 절감했지만 평균 재고가 늘어 회전율은 소폭 하락했다. 이번 조건에서 구간 보정 전후의 발주 성과는 같았다. 구간 포함률 개선과 발주 정책의 경제성을 별도로 검증하는 이유다.

```mermaid
flowchart LR
  ERP[ERP · WMS · Master] --> SQL[PostgreSQL 마감 · GX 검증]
  SQL --> F[Feature Mart] --> M[LightGBM · CQR]
  M --> O[OR-Tools 발주 최적화] --> A[FastAPI · LangGraph]
  A <--> UI[Streamlit 검토]
  A --> D[(결정 이력 · Outbox)]
  M --> E[Evidently 드리프트] --> A
  E --> R[재학습 워커]
  D --> R --> T[MLflow 비교 · 승격 · 롤백]
```

## 데모 실행

**운영 모니터링** · Windows에서 `StockPulse.cmd monitor`, Linux에서 `bash stockpulse.sh monitor`를 실행한다. [Grafana 화면](http://127.0.0.1:53000/d/scm/stockpulse) 상단에서 장애 → 예측 → 발주 순서로 읽는다. [첫 방문자 가이드와 장애 훈련](docs/observability.md)

**통합 데모** · Docker Engine과 Compose v2를 준비하고 Windows의 WSL Ubuntu 환경에서 [StockPulse.cmd](StockPulse.cmd)를 더블클릭한다. Linux에서는 저장소 루트에서 `bash stockpulse.sh`를 실행한다. 기동 검사 후 [대시보드](http://127.0.0.1:58501) · [FastAPI](http://127.0.0.1:58000/docs) · [MLflow](http://127.0.0.1:55000)를 연다. [운영 및 검증 절차](docs/compose.md)

대시보드에서 예측 구간과 급증 알림을 확인하고, 정책별 비용과 코파일럿 보고서를 비교한 후 검토 이력을 조회한다. MLflow에서는 후보 모델과 기존 모델의 지표를 비교할 수 있다.

## CI/CD와 배포 전 품질 기준

[GitHub Actions](.github/workflows/quality.yml)가 push, PR, 수동 실행마다 두 작업을 병렬로 실행한다.

1. PostgreSQL 16에서 마감 검증, API, 학습용 DB를 분리한다. API 테스트가 추가한 경로가 마감 검사 대상을 바꾸던 문제를 방지한다. SQL 계약과 GX 정상·누락 마감, pytest 전체, MLflow 재조회, 백테스트를 검증한다.
2. [격리된 Compose 프로젝트](ci/container.sh)에서 이미지를 빌드하고 Streamlit 체험 전후의 업무 DB 건수를 비교한다. DB와 드리프트 워커를 중단해 Grafana 표시와 알림 발생·해제를 검증한다. DB 복구 시 readiness가 200 → 503 → 200으로 바뀌고 권고·재학습 건수가 보존되는지 확인한다. 통합 테스트를 다시 실행하고 10개 서비스의 상태와 앱 이미지 ID를 검사한다.

[품질 게이트](ci/gate.py)는 테스트 누락 파일·실패·건너뜀, 미검증 MLflow 기록, 평가 구간의 대체 예측을 차단한다. 고정 합성 표본에서 WMAPE는 기준선보다 낮아야 하고 세 분위수의 Pinball Loss는 악화되면 안 된다. 목표 포함률 80%에 ±10%p를 허용하며, 81개 경로에서 정기 발주 대비 총비용과 OTD가 악화되거나 보류·대체 정책이 발생하면 실패한다. 이 허용 범위는 데모용 회귀 검사 기준이다.

**검증 방법** · Actions에서 StockPulse CI/CD → Run workflow → main을 선택하고 publish를 끈 채 실행한다. 두 작업이 성공하고 이미지 ID가 확인되면 **Release gate**가 통과한다. 실행 화면에서 14일간 제공하는 `quality-evidence`를 내려받아 `reports/`에 풀고 저장소 루트에서 `python -m ci.gate reports`로 결과를 다시 계산한다. 게이트 자체의 실패 사례는 `python -m pytest -q tests/test_ci_gate.py`로 확인한다.

## GHCR 이미지 게시와 롤백

**실측 결과** · [기준 이미지 게시](https://github.com/gyull1box/scm-decision-engine/actions/runs/49725364162) 후 [후보 실행](https://github.com/gyull1box/scm-decision-engine/actions/runs/49726462066)에서 pytest 214개와 데이터·컨테이너 품질 게이트를 통과했다. [Compose 실행 로그](https://github.com/gyull1box/scm-decision-engine/actions/runs/49726462066/job/153185581550)에서 `e3fa4a4 → e385172 → e3fa4a4` 세 단계 모두 서비스 10개가 정상이고 스모크 테스트가 각각 3개씩 통과했다. 이전 이미지 활성화부터 복구 검증 완료까지 약 25초가 걸렸다. PostgreSQL 컨테이너 ID와 발주 권고 4건, 재학습 작업 1건의 해시는 유지됐다.

**어떤 버전이 실행 중인지 어떻게 확인할까?** [게시 워크플로](.github/workflows/quality.yml)는 품질 게이트를 통과한 Docker 아카이브의 이미지 ID를 확인하고 재빌드 없이 `ghcr.io/gyull1box/scm-decision-engine:sha-<commit>`에 게시한다. Compose는 레지스트리 다이제스트로 이미지를 고정한다. 게시 작업에만 패키지 쓰기 권한이 있다.

| 단계 | 검증 기준 |
|---|---|
| 기준 버전 기동 | 별도 러너와 전용 Compose 프로젝트에서 GHCR 이미지를 pull한다. |
| 후보로 교체 | 앱 컨테이너 6개의 이미지 ID와 후보 커밋, 전체 10개 서비스 상태를 확인한다. |
| 기준 버전 복원 | GHCR 로그아웃 후 이전 이미지로 되돌린다. PostgreSQL 컨테이너와 권고·재학습 레코드의 해시를 전환 전후로 비교한다. |

**재현 방법** · Actions에서 main 수동 실행 시 `publish`를 켜고 `previous_digest`에 직전 정상 버전의 다이제스트를 입력한다. 첫 게시처럼 비워 두면 게시까지만 수행한다. [실행 명령과 장애 대응](docs/releases.md) · [배포 코드](ci/release.py) · [롤백 검증 코드](ci/verify_release.py)

교체 실패 시 이전 이미지를 자동으로 재기동하고 실패 상태를 반환한다. 이 검증은 격리된 데모의 앱 버전을 전환한다. 운영 서버, DB 스키마, MLflow 모델 별칭은 별도 관리한다.

### 이전 CI에서 발견한 장애 복구 판정 오류

[첫 통합 실행](https://github.com/gyull1box/scm-decision-engine/actions/runs/49715010060)에서 API 복구 후에도 PostgreSQL 컨테이너가 4초 시점에 `starting` 상태여서 Release gate가 게시 경로를 차단했다. 권고 4건과 재학습 작업 1건은 보존됐고 장애 전후 통합 테스트도 각각 3개씩 통과했다. API 응답과 Docker 검사 주기의 차이를 고려해 복구 후 최대 90초 동안 상태를 재확인한다. 제한 시간 내에 정상화되지 않으면 실패한다.

[후속 모니터링 테스트](https://github.com/gyull1box/scm-decision-engine/actions/runs/49735598410/attempts/1)에서는 DB와 드리프트 워커를 함께 재시작할 때 Compose가 API를 `unhealthy`로 판정했다. 약 3.2초 후 정상 상태가 확인됐다. [장애 테스트](tests/monitor_outage.sh)는 이제 DB를 먼저 시작하고 최대 90초 안에 Docker의 API 상태가 `healthy`이고 준비 상태 응답이 HTTP 200일 때만 워커를 시작한다.

## Nginx Blue-Green 전환과 무중단 검증

**Green API를 실제로 중지한 뒤 Blue로 자동 복구하고 다시 Green으로 전환했다.** [전체 CI/CD 실행](https://github.com/gyull1box/scm-decision-engine/actions/runs/49738615377)에서 pytest 228개와 품질 게이트, GHCR 게시, 호스팅 러너 검증, [온프렘 배포](https://github.com/gyull1box/scm-decision-engine/actions/runs/49738615377/job/153226367339)가 모두 통과했다. 기준 이미지는 `32e8cb3`, 신규 이미지는 `10005e9`다.

| 2026-12-16 WSL 실측 · 약 20.73초 | 요청 | 실패 | Nginx 재시도 | 최대 성공 응답 간격 |
|---|---:|---:|---:|---:|
| 인증된 발주 정책 조회 `GET /dashboard/policies` | 208 | 0 | 4 | 104.2ms |
| Streamlit 첫 화면 `GET /` | 208 | 0 | 0 | 101.5ms |

**관측된 읽기 요청 중단 시간은 0초였다.** 두 경로를 각각 100ms 간격으로 호출해 HTTP 200과 응답 본문을 검사했다. 최대 요청 시작 간격은 API 100.5ms, UI 100.3ms였다. 샘플 사이의 짧은 중단은 측정할 수 없다. 최대 성공 응답 간격에는 요청을 보내지 않고 기다린 시간도 포함된다.

| 첫 요청 이후 | 실제 응답 경로 |
|---|---|
| 1.508초 | Nginx가 Green으로 보낸 첫 API 응답 확인 |
| 2.708초 | Green 장애 시 Blue로 재시도한 첫 성공 응답 확인. 이후 설정 복원 전까지 총 4건을 재시도하고 6건은 Blue로 바로 전달 |
| 3.709초 | 설정과 실제 응답 서버 모두 Blue로 복원. 첫 대체 응답부터 약 1초 소요 |
| 13.527초 | 복구와 DB 보존 확인 후 다시 기동한 Green에서 API 응답 확인 |

[416건의 요청 기록](docs/bluegreen-49738615377.tsv)에서 `route`는 Nginx의 주 슬롯, `attempts`는 실제 요청을 보낸 순서다. 컨테이너 주소는 슬롯 이름으로 변환했다. PostgreSQL 컨테이너와 발주 권고 4건·재학습 작업 1건의 해시는 유지됐다.

**적용 범위** · Nginx가 기존 연결을 유지하며 설정을 다시 읽는다. FastAPI와 Streamlit만 교체하고 DB와 워커는 공유한다. 발주 승인 등 쓰기 요청은 중복 처리를 피하려고 프록시 재시도를 끈다. 쓰기 가용성과 기존 WebSocket 세션 연속성은 이번 측정에서 제외했다. 단일 호스트 데모이며 배포 검사 종료 후에는 Nginx의 읽기 요청 대체 경로가 남는다.

[Streamlit](http://127.0.0.1:52850) · [API](http://127.0.0.1:52800/docs) · [재현 및 수동 복구](docs/bluegreen.md) · [Nginx 설정](ci/edge.conf.template) · [배포 코드](ci/bluegreen.py)

## Nginx와 Keepalived로 프록시 장애 복구

**활성 Nginx 프로세스를 종료했을 때 API는 1.752초, 활성 Linux 게스트를 강제 종료했을 때는 3.498초 후 대기 노드에서 첫 정상 응답을 받았다.** 두 장애 모두 요청 실패가 발생했다. 앞선 Blue-Green 실험은 앱 버전 교체를, 이번 실험은 트래픽을 받는 프록시 자체의 장애를 검증한다.

WSL에서 독립 커널을 가진 QEMU 게스트 3대를 실행했다. 프록시 2대가 Keepalived와 VRRP로 VIP `192.168.77.100`을 공유한다. 클라이언트 게스트는 같은 VIP로 계속 요청한다. 두 프록시가 기존 Blue-Green 설정을 읽고 **Green → Blue → Green** 전환을 따라가는 것도 확인했다.

| 2026-12-16 로컬 장애 주입 | 확인 경로 | 실패 / 요청 | 첫 복구 응답 | 최대 성공 응답 간격 |
|---|---|---:|---:|---:|
| Nginx 강제 종료 · edge-11 → edge-12 | API 준비 상태 | 7 / 60 | 1.752초 | 1.645초 |
| Nginx 강제 종료 · edge-11 → edge-12 | Streamlit 상태 | 7 / 60 | 1.750초 | 1.640초 |
| VM 강제 종료 · edge-12 → edge-11 | API 준비 상태 | 16 / 60 | 3.498초 | 3.559초 |
| VM 강제 종료 · edge-12 → edge-11 | Streamlit 상태 | 15 / 60 | 3.187초 | 3.245초 |

각 경로를 200ms 간격으로 호출했다. 복구 시간은 장애 명령부터 상대 프록시가 처리한 첫 정상 응답이 완료될 때까지다. 장애 후 복귀한 노드는 VIP를 다시 가져오지 않고 대기했다. [240건의 요청 기록](docs/ha-requests.tsv)과 [VRRP 상태 및 부팅 ID](docs/ha-vrrp.log.txt)로 인계와 재부팅을 확인할 수 있다.

[GitHub Actions의 독립 재현](https://github.com/gyull1box/scm-decision-engine/actions/runs/49744188610)에서도 두 장애 전환이 성공했다. API 복구 시간은 Nginx 종료 후 1.336초, VM 종료 후 2.698초였다. [전체 CI](https://github.com/gyull1box/scm-decision-engine/actions/runs/49744154221)에서는 pytest 233개와 데이터·컨테이너 품질 게이트를 통과했다.

**검증 범위** · 환경별로 한 호스트 안의 가상 머신을 사용했다. 실제 물리 서버 장애, DB 이중화, 기존 WebSocket 세션, 발주 쓰기 가용성은 검증하지 않았다. Streamlit 내부 API 호출은 기존 단일 `bg-edge`에 의존한다.

[VIP 경유 API](http://127.0.0.1:53800/health/ready) · [Streamlit](http://127.0.0.1:53850) · [구성·측정 방법과 재현 명령](docs/ha.md) · [장애 주입 워크플로](.github/workflows/ha.yml)

## PostgreSQL Primary 장애와 발주 데이터 보존

**[GitHub Actions 장애 실험](https://github.com/gyull1box/scm-decision-engine/actions/runs/49747412745)에서 pg1을 강제 종료하자 동기 대기 노드 pg3가 자동 승격됐다.** Patroni와 etcd 3대가 리더를 관리하고 HAProxy가 쓰기 연결을 새 Primary로 전달했다. 복귀 후 pg2는 동기, pg1은 비동기 복제본으로 참여했다.

| 2026-12-16 측정 경로 | 실패 / 시도 | 첫 성공까지 | 최대 성공 응답 간격 |
|---|---:|---:|---:|
| HAProxy → PostgreSQL 검증용 쓰기 | 75 / 160 | 18.969초 | 19.001초 |
| Keepalived VIP → Nginx → Blue-Green API → HAProxy → 승인 이력 조회 | 93 / 160 | 23.303초 | 23.503초 |

Primary 컨테이너 종료 시각부터 각 경로에서 새 요청이 처음 성공할 때까지 측정했다. 요청 간격은 250ms다. 장애 전 성공한 13건을 포함해 **성공 응답을 받은 쓰기 85건 중 유실은 0건**이었다. 응답 실패 후 실제 커밋된 건도 없었다. 동일한 승인을 재전송한 뒤 권고·승인·발주 이벤트가 각각 1건임을 확인했고, 재합류한 세 노드의 업무 데이터와 쓰기 원장도 일치했다.

단일 러너의 격리된 합성 환경에서 한 번 측정한 결과다. 기존 데모 DB는 유지했다. 단일 HAProxy 장애와 물리 서버 장애는 검증 범위에서 제외했다.

[아키텍처와 재현 가이드](docs/dbha.md) · [측정값 320건](docs/dbha-traffic.tsv) · [검증 결과와 해시](docs/dbha-result.json) · [최신 DB 테스트](https://github.com/gyull1box/scm-decision-engine/actions/workflows/dbha.yml)

## 온프렘 자동 배포와 API 장애 검증

**[2026-12-16 전체 CI/CD 실행](https://github.com/gyull1box/scm-decision-engine/actions/runs/49733146055)에서 6개 작업이 모두 통과했다.** 커밋 `32e8cb3`을 빌드한 뒤 검증한 이미지를 재빌드 없이 GHCR에 게시하고, WSL Ubuntu의 일회성 Self-hosted Runner로 배포했다. 전체 실행은 15분 25초, 온프렘 작업은 4분 23초가 걸렸다.

| 단계 | 검증 결과 |
|---|---|
| [데이터·모델](https://github.com/gyull1box/scm-decision-engine/actions/runs/49733146055/job/153203811555) | SQL·GX 검사와 pytest 222개 통과. WMAPE 8.28%, Coverage 86.10%, OTD 96.43% |
| [이미지 빌드](https://github.com/gyull1box/scm-decision-engine/actions/runs/49733146055/job/153203811185)와 [Release gate](https://github.com/gyull1box/scm-decision-engine/actions/runs/49733146055/job/153206321784) | 새 Compose 환경에서 기동·복구 테스트 후 두 병렬 작업의 성공과 이미지 ID 확인 |
| [GHCR 게시](https://github.com/gyull1box/scm-decision-engine/actions/runs/49733146055/job/153206388865) | 테스트한 아카이브의 이미지 ID 대조 후 커밋 태그로 게시. 다이제스트 `4c612ce2…88165ed0`을 다음 작업에 전달 |
| [호스팅 러너](https://github.com/gyull1box/scm-decision-engine/actions/runs/49733146055/job/153207185115) | 기준 버전 → 후보 → 기준 버전 전환. 세 단계 모두 서비스 10개 정상, 스모크 테스트 각 3개 통과 |
| [온프렘 배포](https://github.com/gyull1box/scm-decision-engine/actions/runs/49733146055/job/153209019386) | 후보 API 중지 감지 → 캐시된 기준 버전 자동 복구 → DB 보존 확인 → 정상 후보 재배포 |

### 장애가 나면 어떤 버전이 남을까?

후보 API를 실제로 중지하자 배포 코드가 `exited` 상태를 감지하고 직전 정상 이미지 `e385172`를 복구했다. **API 중지 확인부터 복구 검증 완료까지 43.16초**가 걸렸다. [호스트 로그 발췌](docs/onprem-49733146055.txt)의 `15:28:20.353`부터 `15:29:03.513`까지 측정한 한 차례의 결과이며, 서비스 10개와 앱 이미지 ID 6개 확인, 스모크 테스트 3개 실행을 포함한다.

훈련에서는 복구 검증 후 후보를 다시 배포했다. 최종 API의 OCI revision은 `32e8cb3`과 일치했고, 배포 전후 PostgreSQL 컨테이너 ID와 발주 권고 4건·재학습 작업 1건의 해시가 유지됐다. [기존 두 이미지로 진행한 별도 훈련](https://github.com/gyull1box/scm-decision-engine/actions/runs/49730346067)과 달리 이번에는 새 이미지의 빌드부터 온프렘 재배포까지 하나의 실행으로 연결했다.

**실행 조건** · 공개 저장소이므로 호스트에서 다이제스트를 한 번 승인한다. 러너에 Docker 소켓을 연결하지 않는다. 합성 데이터 전용 환경에서 `onprem_drill`을 켰을 때만 API를 중지한다. 일반 배포는 자동 복구가 성공해도 실패를 반환하고 후보를 재시도하지 않는다. 배포 종료 후의 장애와 DB 마이그레이션은 자동 롤백 범위에 포함되지 않는다.

[러너 등록과 장애 재현 가이드](docs/onprem.md) · [게시 워크플로](.github/workflows/quality.yml) · [온프렘 작업](.github/workflows/onprem.yml) · [호스트 코드](ci/onprem.py)

## 단계별 구현과 재현 자료

| 단계 | 산출물 | 검증 기준 |
|---|---|---|
| 01 시스템 설계 | [아키텍처와 승인 시퀀스](docs/architecture.md) | 배치·근실시간 경계, 재처리, 권한, 비용 평가 조건 |
| 02 데이터 모델 | [ERD와 결함 재현](docs/data-troubleshooting.md), [DDL](sql/01_schema.sql) | 오류 격리, 수량 보존, 미래 정보 배제 |
| 02 마감·피처 | [정제 SQL](sql/02_close.sql), [피처 SQL](sql/04_features.sql), [GX](src/data_quality/check.py) | 회귀 테스트, 정상 마감 통과 및 누락 차단 |
| 03 학습용 Feature Mart | [학습·추론 SQL](sql/05_lightgbm.sql), [실행법과 테스트 결과](docs/feature-mart.md) | 28일 다중 시점 입력, 미래 정보 누출 방지, 원천 수량 보존 |
| 04 주간 기준선 | [Seasonal Naive](src/forecasting/seasonal_naive.py), [백테스트 및 검증 결과](docs/seasonal-naive.md) | 결측 대체, 보류, WMAPE, Pinball Loss |
| 05 분위수 예측 | [LightGBM](src/forecasting/quantiles.py), [기준선 비교와 재현 절차](docs/quantile-backtest.md) | P10·P50·P90, 기준선 대체, 동일 시점 평가 |
| 06 실험 추적과 레지스트리 | [MLflow 연동](src/forecasting/tracking.py), [등록·재시도·조회 방법](docs/mlflow.md) | 실행별 지표, 버전 재로딩, 장애 복구 |
| 07 예측 구간 보정 | [Conformal 모델](src/forecasting/conformal.py), [시점 분할과 MLflow 실험 결과](docs/conformal.md) | 동일 행의 포함률, 구간 폭, Pinball Loss 비교 |
| 08 안전재고와 발주량 | [OR-Tools 최적화](src/optimization/replenish.py), [정책 시뮬레이션과 결과](docs/replenishment.md) | 81개 리드타임 경로의 OTD, 회전율, 비용 |
| 09 발주 검토 API | [FastAPI](src/api/main.py), [승인 계약과 실행 예제](docs/approval-api.md) | 권고 버전, 승인·수정·반려, 동시 요청과 롤백 |
| 10 SCM 코파일럿 | [LangGraph](src/agent/workflow.py), [시연과 검증](docs/copilot.md) | 수요 급증, 행사·재고 분석, 시뮬레이션과 보고서, 승인 중단·재개 |
| 11 현업 대시보드 | [Streamlit](dashboard/app.py), [실행 및 화면 검증](docs/dashboard.md) | 수요 구간·알림·정책 KPI·보고서, 결정 이력, 연결 장애 시 쓰기 차단 |
| 12 드리프트 | [Evidently](src/monitoring/drift.py), [검출·주입·화면 검증](docs/drift.md) | 재고 분포, D+1 잔차와 MAE, LangGraph 검토 의견 및 알림 |
| 13 자동 재학습 | [워커](src/forecasting/retrain.py), [운영 절차와 검증](docs/retraining.md) | 드리프트·결정 이력, 동일 시점 성능 비교, MLflow 승격과 롤백 |
| 14 통합 기동 | [Docker Compose](docker-compose.yml), [검증 기록](docs/compose.md) | 6개 서비스 헬스체크, 모델 등록·승격, 장애 복구와 영속성 |
| 15 CI/CD | [워크플로](.github/workflows/quality.yml), [게이트 테스트](tests/test_ci_gate.py) | SQL·예측·비용 회귀, 컨테이너 복구, 검증 이미지 게시 조건 |
| 16 운영 모니터링 | [Grafana](ops/dashboards/scm.json), [알림](ops/rules.yml), [운영 가이드](docs/observability.md) | 지연·오류·워커·평가·드리프트·발주 지표, 장애 발생과 해제 |
| 17 GHCR 배포 | [버전 전환과 복구](docs/releases.md), [실패 경로 테스트](tests/test_release.py) | 다이제스트 고정, 배포 전후 데이터 비교, 이전 이미지 복구 |

데이터 마감과 피처 추출은 PostgreSQL에서 실행한다. LangGraph가 급증을 분석하고 FastAPI가 검토 결정을 저장한다. 통합 데모는 합성 데이터를 사용하며 ERP 발주 요청을 Outbox까지만 기록한다.

## 1. 원본 없이 회귀 테스트 실행

PostgreSQL 15 이상과 psql을 사용한다. 아래 명령은 로컬 DB 생성 권한이 있는 계정 기준이다. 전용 빈 DB에서 한 번만 실행한다. 테스트 데이터가 남으므로 실사용 DB와 분리한다.

```powershell
git clone https://github.com/gyull1box/scm-decision-engine.git
Set-Location scm-decision-engine
createdb -U postgres stockpulse_test
psql -X -U postgres -d stockpulse_test -f tests/verify.sql
```

[테스트 진입점](tests/verify.sql)은 스키마와 함수를 설치한 다음 네 시나리오 파일을 실행한다. SQL 오류 또는 기대값 불일치 시 중단한다. 다시 실행할 때는 다른 빈 DB를 지정한다.

| 마감 시각 KST | 기대 결과 |
|---|---|
| 06시 05분 | 미등록 단위와 수불 누락으로 차단 |
| 06시 12분 | 단위 정정 후 수불 누락으로 차단 |
| 06시 20분 | 복원 잔고 27 EA로 통과 |
| 06시 35분 | 실사 28 EA와 계산 27 EA 불일치로 차단 |
| 06시 45분 | 정정된 실사 27 EA, 수요 8 EA, 순판매 7 EA |
| 06시 55분 | 주문 초과 취소로 차단 |

위 여섯 시점은 출력 후 롤백된다. 이어지는 2017년 1월 5~7일의 3일치 합성 입력은 GX 검증을 위해 커밋된다.

## 2. Python 품질 계약 확인

Python 3.11 기준이다. DATABASE_URL은 테스트 DB를 가리키는 환경 변수로 설정한다. 비밀번호는 로컬 자격 증명 저장소 또는 pgpass를 사용한다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dq.txt
$env:DATABASE_URL='postgresql://postgres@127.0.0.1:5432/stockpulse_test'
.\.venv\Scripts\python.exe -m src.data_quality.check 2017-01-06
.\.venv\Scripts\python.exe -m src.data_quality.check 2017-01-08
```

첫 실행은 판매 0건의 정상 마감으로 PASS, 두 번째는 미마감으로 종료 코드 1이 기대된다. [CI](.github/workflows/quality.yml)도 같은 검사를 수행한다.

## 3. 공개 데이터로 한 품목 마감

별도 빈 DB에서 저장소 루트 기준으로 다음 명령을 psql에 입력한다. [Store Item Demand](https://www.kaggle.com/competitions/demand-forecasting-kernels-only/data)의 train.csv를 직접 내려받아 루트에 둔다. 첫 행은 date,store,item,sales 헤더다.

```sql
\set ON_ERROR_STOP on
\i sql/01_schema.sql
\i sql/02_close.sql
\i sql/04_features.sql
\i sql/05_lightgbm.sql
\copy raw.sales(day,store,item,sales) FROM 'train.csv' CSV HEADER
\i sql/03_seed.sql
BEGIN ISOLATION LEVEL REPEATABLE READ;
WITH sample AS (
 SELECT min(day) AS d FROM raw.sales WHERE store=1 AND item=1
)
SELECT mart.close_day(1,1,d,((d+1)+time '06:10') AT TIME ZONE 'Asia/Seoul')
FROM sample;
COMMIT;
SELECT r.day,s.sales,d.demand,d.closing,r.status
FROM ops.run r JOIN raw.sales s ON (r.site,r.sku,r.day)=(s.store,s.item,s.day)
LEFT JOIN mart.daily d USING(run_id);
```

기대 결과는 READY, sales = demand, closing = 100이다. [합성 스크립트](sql/03_seed.sql)는 수량 보존 검증용이다. 합성 재고를 정책 성과로 보고하지 않는다.
