# LightGBM 분위수 모델과 주간 기준선 비교

[모델](../src/forecasting/quantiles.py) · [학습 SQL](../sql/07_training.sql) · [공통 평가 SQL](../sql/06_seasonal_naive.sql) · [비교 실행기](../src/forecasting/compare.py) · [테스트](../tests/test_quantiles.py)

## 결과와 의사결정

2026년 12월 16일 PostgreSQL 16.14, Python 3.12, LightGBM 4.6.0에서 실행했다. 서로 다른 합성 시나리오를 각각 두 번 실행해 동일한 점수와 교차 건수를 확인했다. 각 시나리오는 거점 1개와 SKU 1개를 사용한다.

| 합성 데이터 | 모델 | WMAPE | Pinball P10 | P50 | P90 |
|---|---|---:|---:|---:|---:|
| 60일, 140행 | Seasonal Naive | 73.5484% | 1.914286 | 1.628571 | 1.342857 |
| 60일, 140행 | LightGBM | 61.7186% | 0.632883 | 1.366626 | 0.527448 |
| 366일, 784행 | Seasonal Naive | 22.0690% | 5.728699 | 5.235332 | 4.741964 |
| 366일, 784행 | LightGBM | 8.2765% | 0.751269 | 1.963388 | 0.816369 |

- [기존 단기 예제](../tests/lightgbm_pipeline.sql)는 ERP/WMS 마감에서 만든 0~9 EA의 10일 반복 수요다. 학습 231행 중 최장 horizon은 21일이다. 학습에 등장하지 않은 22~28일차도 평가에 포함한다. WMAPE는 11.83%p 낮아졌다.
- [장기 예제](../tests/quantile_history.sql)는 2024년 마트에 직접 입력한 수요다. 기본 40 EA에 주말 14 EA, 35일 전 공지된 할인 행사 기간 24 EA, 날짜별 −6~6 EA 변동을 더했다. 학습 7,378행은 1~28일차를 포함한다. WMAPE가 13.79%p 낮아졌다. 행사 정보가 없는 단순 주간 기준선과 비교한 결과로, 행사 피처와 모델 효과를 분리한 실험은 아니다.
- P10~P90 사이에 실제 수요가 들어온 비율은 단기 77/140(55.00%), 장기 512/784(65.31%)였다. 양 끝을 포함했다. 두 실험 모두 명목 80%에 못 미친다. 안전재고에 사용하기 전 별도 검증 기간에서 horizon별 과소·과대 추정 빈도를 확인하고 분위수를 보정해야 한다.
- 같은 대상일을 여러 원점에서 평가하므로 관측이 서로 독립적이지 않다. 이 결과로 실데이터의 우위, 납기 준수율, 비용 절감액을 추론할 수 없다.

## 학습과 평가의 경계

1. 예측 원점은 매일 KST 06시 10분이다. 각 학습 행은 해당 원점까지 수신된 마감과 행사만 사용한다. 학습 정답은 최초 평가 원점까지 알려진 것만 사용한다. 각 경로의 첫 평가 대상일과 학습 대상일이 겹치면 실행기가 중단한다.
2. 단기 학습 원점은 2025년 1월 8~28일, 평가 원점은 1월 29일~2월 2일이다. 장기 학습 원점은 2024년 1월 29일~10월 31일, 평가 원점은 11월 1~28일이다. 평가 기간에는 모델 가중치를 고정하고 두 모델의 입력 이력만 매일 갱신한다.
3. 세 모델은 공통 18개 피처를 쓰며 horizon을 포함해 28일을 직접 예측한다. site와 sku는 범주형이다. 피처 목록에 정답, label_run_id, 미래 마감 정보는 없다. 학습 설정은 quantile 목적함수, alpha 0.1/0.5/0.9, 80라운드, 학습률 0.06, 최대 잎 15개, 잎당 최소 8건, seed 42, 스레드 1개다. 검증 결과에 맞춘 튜닝은 하지 않았다.
4. 두 모델은 같은 행에서 추론한다. (origin_at, site, sku, horizon) 중복을 금지한다. 실제 수요가 확정되고 두 모델 모두 예측 가능한 행만 비교한다. LightGBM이 기준선으로 대체된 행은 별도 집계하고 모델 점수에서 제외한다. 이번 두 실험은 각각 140/140, 784/784행을 채점했다. 대체·보류는 모두 0건이다.
5. WMAPE는 절대오차 합을 실제 수요 합으로 나눈다. LightGBM은 P50을 쓴다. 분모가 0이면 null이다. Pinball은 잔차 e = 실제 − 예측에 대해 max(q·e, (q−1)·e)의 행 평균이며 단위는 EA다. 기준선은 세 손실에 같은 점 예측을 사용한다. LightGBM은 각 분위수를 사용한다.
6. 원시 예측이 교차하면 세 값을 오름차순으로 재배열하고 crossed를 기록한다. 단기 6건, 장기 41건이었다. 표의 지표는 보정 후 결과다.

## 예외 처리와 운영

학습에 유효한 행이 28개 미만이거나 학습 실패, 모델 파일 누락, 피처 불일치, 추론 예외, 음수·무한대·NaN 출력이 발생하면 [주간 기준선](seasonal-naive.md)을 호출한다. 28행은 초기 최소치이며 전체 horizon에 대한 학습을 보장하지 않는다. 관측 이력이 부족한 경로도 기준선을 사용한다. 일부 시차 피처의 SQL NULL은 LightGBM 결측값으로 전달한다.

대체 시 세 슬롯에 같은 값을 담고 method와 reason을 기록한다. 이 값으로 불확실성 구간을 해석하지 않는다. 직전 마감이나 대체 근거가 없으면 hold를 반환한다. DB 연결이 끊기면 원천 피처를 읽을 수 없어 실행을 보류한다. 비교할 행이 없을 때도 종료 코드 2를 반환한다.

## 재현 절차

저장소 루트와 활성화한 Python 가상환경을 기준으로 한다. 전용 빈 테스트 DB를 사용한다. 기존 60일 테스트 DB가 있다면 생성과 첫 SQL 설치를 생략한다. 장기 예제는 한 번만 추가한다.

```powershell
python -m pip install -r requirements-test.txt
createdb -U postgres stockpulse_compare
$env:DATABASE_URL='postgresql://postgres@127.0.0.1:5432/stockpulse_compare'
$env:PIPELINE_TEST_URL=$env:DATABASE_URL
psql -X $env:DATABASE_URL -f tests/lightgbm_pipeline.sql
python -m pytest -q tests
psql -X $env:DATABASE_URL -f tests/quantile_history.sql
python -m src.forecasting.compare --start 2025-01-08T06:10+09:00 --first 2025-01-29T06:10+09:00 --days 5 --cutoff 2025-03-02T06:10+09:00 --out .local/short
python -m src.forecasting.compare --start 2024-01-29T06:10+09:00 --first 2024-11-01T06:10+09:00 --days 28 --cutoff 2024-12-31T06:10+09:00 --out .local/long
```

실측 결과는 **49 passed in 7.83s**다. 기존 27건과 신규 22건을 포함한다. 잘못된 입력, 학습·추론 장애, 모델 저장 및 재로딩, 교차 보정, 수작업 지표 검산, 기준선 대체 행 제외와 PostgreSQL 통합을 검사했다. PIPELINE_TEST_URL이 없으면 DB 테스트는 건너뛴다.

매 실행에는 새 출력 경로를 지정한다. 정상 실행 시 p10.txt, p50.txt, p90.txt, metrics.json, audit.jsonl을 저장한다. 감사 파일에는 원점, 정답 버전, 참조일, 세 예측값, 기준선, 대체 사유와 비교 포함 여부가 남는다. 입력 행은 공통 평가 SQL의 dict_row 형식을 사용한다.

```python
from pathlib import Path
from src.forecasting.quantiles import QuantileModel

model = QuantileModel.load(Path(".local/long"))
# row는 공통 SQL에서 읽은 한 행이다.
result = model.predict(row)
```
