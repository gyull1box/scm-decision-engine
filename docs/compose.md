# 14 · StockPulse 통합 기동

## 실행

Windows에서는 WSL 2 Ubuntu 안의 Docker Engine과 Compose v2, Buildx를 사용한다. [StockPulse.cmd](../StockPulse.cmd)를 더블클릭하면 WSL의 root 계정으로 저장소의 기동 스크립트를 실행하고 성공 후 기본 브라우저를 연다. 신뢰하는 체크아웃에서만 실행한다. Linux에서는 Docker 접근 권한이 있는 계정으로 아래 명령을 쓴다. Bash, OpenSSL, tar가 필요하다. 최초 빌드에는 이미지·패키지 다운로드를 위한 인터넷 연결이 필요하다.

```bash
bash stockpulse.sh
bash stockpulse.sh ps -a
bash stockpulse.sh logs --tail 25 drift retrain
bash stockpulse.sh test
```

Windows 터미널의 경우 같은 폴더에서 `.\StockPulse.cmd test` 등으로 실행한다. Windows Docker Desktop을 설치할 필요는 없다. WSL 세션 연결 시간 초과가 발생하면 Ubuntu 터미널에서 저장소로 이동해 직접 실행한다. WSL에 다른 워크로드가 많으면 메모리 여유를 확인한다.

| 서비스 | 주소 또는 검사 | 역할 |
|---|---|---|
| postgres | 내부 postgres:5432, pg_isready | 마트, 승인, 체크포인트와 작업 이력 |
| api | [준비 상태](http://127.0.0.1:58000/health/ready) · [OpenAPI](http://127.0.0.1:58000/docs) | DB 조회와 스키마 확인, 현업 승인 API |
| dashboard | [대시보드](http://127.0.0.1:58501) · /_stcore/health | 전용 데모 승인자 buyer로 연결 |
| mlflow | [MLflow](http://127.0.0.1:55000) · /health | SQLite 메타데이터와 아티팩트 HTTP 제공 |
| drift | 마지막 성공 시각 | 최신 READY 마감별 저장 예측에 대해 Evidently 실행 |
| retrain | 마지막 성공 시각 | 등록 버전의 미처리 알림·결정 집계, 후보 검증 및 승격 |

[Compose](../docker-compose.yml)는 DB 준비 후 init에서 DDL과 LangGraph 체크포인트를 설치한다. API와 MLflow가 준비되면 seed가 4개 SKU의 141일 합성 마감 데이터를 생성한다. init과 seed의 정상 종료 코드는 0이다. 두 작업은 상시 실행 서비스 수에서 제외한다. 준비된 모델을 통해 현 마감의 28일치 예측을 저장하고 FastAPI로 코파일럿 검토를 요청한다. 첫 드리프트 검사가 완료된 뒤 재학습 워커가 시작된다. 모든 서비스가 준비된 뒤 [수용 테스트](../tests/compose_smoke.py)를 실행한다. 웹 서비스는 호스트 127.0.0.1에만 바인딩한다.

## 운영 및 복구

- 프로젝트 이름은 stockpulse다. pgdata와 registry 이름의 볼륨이 각 DB와 MLflow 아티팩트를 보존한다. `bash stockpulse.sh down`은 컨테이너와 네트워크를 정리하고 볼륨은 유지한다. 다시 시작할 때는 `bash stockpulse.sh`를 실행한다. 기존 권고가 만료돼도 재시작으로 날짜를 조작하거나 초기화하지 않는다.
- 최초 생성한 .local/stockpulse.env의 DB 비밀번호와 API 토큰은 재사용한다. Git과 빌드 컨텍스트에서 제외된다. 삭제하면 기존 볼륨의 자격 증명과 일치하지 않을 수 있다. 전체 compose config에는 토큰이 노출될 수 있으므로 검증 시 config -q를 사용한다. 이 설정은 1인용 로컬 데모다. 공용망에는 별도 인증, TLS, 사용자별 토큰과 제한된 DB 역할이 필요하다.
- 포트와 검사 주기는 예를 들어 `UI_PORT=58502 API_PORT=58002 MLFLOW_PORT=55002 POLL_SECONDS=120 bash stockpulse.sh`로 조정한다. 기본 주기는 300초, 최소 60초다. 건강 검사는 10초마다 수행한다. 워커는 검사 후 성공 시각을 파일에 기록한다. 주기보다 180초 이상 늦거나 오류로 표시가 지워지면 검사에 실패한다. 컨테이너가 종료되면 unless-stopped 정책을 적용한다. unhealthy 자체는 Docker가 자동 재시작하지 않으므로 워커가 30초 뒤 직접 재시도한다.
- 데이터 부족 시 드리프트 검사는 HOLD 근거를 남긴다. 엔진 실패와 DB·MLflow 연결 장애는 정상 처리로 표시하지 않는다. FastAPI는 DB 준비 실패 시 503을 반환한다. 대시보드는 마지막 정상 화면을 읽기 전용으로 표시한다. 재학습은 기존 승격 이력과 작업 상태를 이용해 재시도한다. [승격·롤백 절차](retraining.md)를 참조한다.
- 모델 저장소는 컨테이너에서 SCM_MLFLOW_URI를 사용한다. 로컬 Python 실행 시 환경변수를 생략하면 기존 SQLite 저장소를 유지한다. MLflow 서버 자체의 추가 작업 실행은 비활성화하고 StockPulse 워커에서만 재학습한다.
- 데모는 과거 56일의 D+1 예측에 의도적으로 오차를 주입한다. 최신 28일치 예측은 실제 등록 모델 출력이다. 매 주기 새 ERP 이력을 생성하지 않는다. 실제 운영 연동에는 외부 마감 작업에서 새 예측을 적재해야 한다. SCM_DEMO=0은 초기화와 champion 등록을 별도 완료한 환경용이다. 빈 레지스트리에서는 자동으로 모델을 고르지 않아 재학습 워커가 준비되지 않는다.
- 비파괴 수용 검사는 조회만 수행한다. DB 장애 시험은 로컬 데모에서만 `bash tests/compose_outage.sh`로 실행한다. 짧은 동안 PostgreSQL이 중단되므로 다른 사용자가 없을 때 실행한다.

## 실제 검증 · 2026-12-16

Windows의 WSL 2 Ubuntu에서 Docker Engine 29.1.3, Compose 2.40.3, PostgreSQL 16.16과 Python 3.12 공통 이미지를 사용했다. 기본 포트에서 기동했다. 첫 시도에서는 seed의 중첩 트랜잭션이 실패했다. 예측 저장 함수가 직접 트랜잭션을 시작하도록 연결을 바꿔 기존 볼륨에서 복구했다. MLflow의 별도 작업 실행 기능을 끈 뒤 다시 기동했다. WSL 명령 세션 시간 초과가 간헐적으로 발생해 Windows 실행기는 --exec 방식으로 변경했다.

| 항목 | 실측 결과 |
|---|---|
| 기동 | 상시 서비스 6개 healthy, init·seed 종료 코드 0 |
| 호스트 조회 | FastAPI, Streamlit, MLflow 헬스 URL 모두 HTTP 200 |
| API 및 워커 | 권고 4건, 수요 급증 4건, 드리프트 3건, 판정 보류 0건 |
| 재학습 | 드리프트 3건으로 학습 10,360행, 평가 1,624행, v1에서 v2 승격 |
| 컨테이너 재기동 | 재학습 SKIPPED, 활성 버전 2, 기존 작업 1건 유지 |
| DB 장애 시험 | 준비 상태 200 → 503 → 200, 전후 권고 4건 및 작업 1건 동일 |
| 테스트 | Windows 전체 pytest 172개 통과(143.75초, 외부 의존성 경고 11건), 복구 후 StockPulse.cmd test 3개 통과(0.87초) |

| 합성 데모 | WMAPE | 평균 Pinball Loss | P10~P90 Coverage |
|---|---:|---:|---:|
| 기존 v1 | 21.26% | 2.2941 | 54.86% |
| 후보 v2 | 19.22% | 2.1120 | 74.51% |

기동일에 맞춰 과거 날짜를 생성하므로 재실행 날짜에 따라 수치와 승격 결과는 달라질 수 있다. 성능 결과는 실험용이며 실제 절감액을 나타내지 않는다. 이번 데모의 첫 재학습에는 현업 피드백 가중치가 없었다.
