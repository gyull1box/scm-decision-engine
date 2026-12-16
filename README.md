# StockPulse · SCM 수요 예측 및 발주 의사결정

ERP 주문과 WMS 수불을 같은 영업일 기준으로 대사하고, 신뢰할 수 있는 마감만 예측 입력으로 전달한다. 최종 목표는 불확실한 수요와 조달 기간을 반영한 발주로 납기 준수율과 재고 비용의 균형을 찾는 것이다.

**통합 데모** · Docker Engine과 Compose v2를 준비하고 Windows의 WSL Ubuntu 환경에서 [StockPulse.cmd](StockPulse.cmd)를 더블클릭한다. Linux에서는 저장소 루트에서 `bash stockpulse.sh`를 실행한다. 기동 검사 후 [대시보드](http://127.0.0.1:58501) · [FastAPI](http://127.0.0.1:58000/docs) · [MLflow](http://127.0.0.1:55000)를 연다. [운영 및 검증 절차](docs/compose.md)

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
