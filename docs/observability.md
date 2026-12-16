# StockPulse 운영 화면 읽기

저장소에서 `bash stockpulse.sh monitor` 또는 Windows의 `StockPulse.cmd monitor`를 실행한다. 기본 데모에 Grafana, Prometheus, Alertmanager, 로컬 알림 수신기를 더한다. 이미 데모가 실행 중이라면 같은 프로젝트와 볼륨을 사용한다. WSL 자원이 부족하면 다른 데모를 동시에 띄우지 않는다.

## 처음 1분

1. [Grafana](http://127.0.0.1:53000/d/scm/stockpulse) 상단의 네 카드를 확인한다. 모두 UP이고 긴급 장애가 0이면 예측으로 넘어간다. DOWN이면 발주 확정을 보류하고 맨 아래 발생 중인 알림과 [Alertmanager](http://127.0.0.1:53993)를 본다. 제목 옆 정보 아이콘은 읽는 법을 보여 준다.
2. 워커가 UP인데도 주의 알림이 있다면 최근 24시간의 변화 신호를 확인한다. 데모는 데이터 변화만 1건, 오차 변화만 1건, 동시 변화 1건을 주입한다. 각 신호가 2건씩 보여도 사건은 3건이다. [현업 화면](http://127.0.0.1:58501)에서 해당 품목과 코파일럿 근거를 확인한다.
3. 최근 완료된 재학습에서 후보의 WMAPE·Pinball은 낮아졌는지, 포함률은 80%에 가까워졌는지 본다. 후보가 배포됐는지는 [MLflow](http://127.0.0.1:55000)에서 champion을 확인한다. 모의 발주는 같은 28일 수요와 81개 리드타임 경로를 쓴다. 정기 발주보다 납기 준수율이 높아도 회전율과 비용을 함께 확인한다. 실제 권고 검토와 승인·수정·반려는 현업 화면에서 진행한다.

## 장애가 보일 때

| 현상 | 확인과 조치 |
|---|---|
| API 수집 DOWN 또는 TargetDown | [수집 대상](http://127.0.0.1:53990/targets)에서 job을 찾고 `bash stockpulse.sh monitor logs --tail 40 api drift retrain`으로 확인한다. API 카드가 UP이어도 DB가 DOWN이면 업무 요청이 실패할 수 있다. |
| DatabaseUnavailable | DB 조회 실패 시 평가·검토·드리프트 수치를 제거한다. 헬스체크가 200으로 돌아오고 다음 수집에서 DB가 UP인지 확인한다. |
| HighErrorRate 또는 SlowAPI | 헬스체크 포함 최근 2분의 5xx가 요청 5건 이상에서 5%를 15초 초과하거나, P95가 1초를 1분 초과하면 경고한다. P95는 히스토그램 기반 추정치다. |
| WorkerUnhealthy | 마지막 폴링 실패 또는 성공 이후 폴링 간격 + 180초 경과가 1분 이어지면 발생한다. 재학습할 이벤트가 없는 정상 폴링도 성공이다. |
| DriftDetected 또는 ModelRegression | 최근 24시간 신호 및 후보의 기존 대비 WMAPE 악화를 확인한다. 드리프트는 품목 검토의 근거이며 자동 승인 조건으로 사용하지 않는다. |
| EvaluationMissing, SimulationMissing, DeliveryRisk | 평가 이력 부재, 손상된 정책 자료, 보정 후 모의 OTD 95% 미만을 구분한다. 평가 이력 없는 빈 환경에서는 5분 뒤 경고한다. |

수집은 10초, 규칙 평가는 5초마다 수행한다. 수집 시 DB는 읽기 전용이며 쿼리 제한은 2.5초다. 메트릭 포트 충돌 시 API와 워커는 본래 업무를 계속한다. 관측 실패를 0으로 해석하지 않는다. API와 워커의 9100 포트는 Compose 내부에서만 사용한다. 익명 Viewer와 로컬 루프백은 단일 사용자 데모용이다. 외부 공개 전 인증과 접근 제어가 필요하다. 시계열 보관은 7일 또는 512MB로 제한한다.

## 재현과 검증

[GitHub Actions 장애 훈련 기록](https://github.com/gyull1box/scm-decision-engine/actions/runs/49719120501)에서 pytest 200개와 기동·복구 직후 통합 테스트 각 3개를 통과했다. 정상·장애·복구 시점마다 Grafana의 쿼리 18개를 검사했다. 데모 재학습의 WMAPE는 기존 21.26%, 후보 19.22%였으며 구간 포함률은 54.86%와 74.51%였다. 이 평가는 README의 별도 784행 백테스트와 평가 표본이 다르다.

**장애 화면 읽기** · 아래는 첫 훈련 화면이다. API가 살아 있어도 DB 조회와 드리프트 워커는 DOWN이다. 권고와 평가 수치는 사라지고 파일 기반 모의 발주 결과는 남는다. 이때 모의 수치로 발주를 확정하지 않는다. 수신기에서 DatabaseUnavailable과 TargetDown이 모두 발생한 뒤 해제됐고 readiness는 200 → 503 → 200으로 복구됐다. 이후 버전은 하단 알림명을 한글로 표시하고 서버 오류율 축을 0~100%로 고정한다.

![DB와 드리프트 워커 중단 시 Grafana 화면](grafana-outage.png)

- `bash stockpulse.sh monitor ps`로 서비스 상태를 보고 `bash stockpulse.sh monitor logs receiver`에서 firing과 resolved를 확인한다. 외부 발송은 구성하지 않았다. 모니터링 호스트 자체의 중단은 외부 감시가 필요하다.
- `python -m pytest -q tests/test_observability.py`를 실행한다. PostgreSQL 통합 테스트는 `tests/verify.sql`을 적용한 전용 DB의 API_TEST_URL이 필요하다.
- 장애 훈련은 빈 전용 환경에서만 진행한다. `export COMPOSE_PROJECT_NAME=pulseops` 후 `bash stockpulse.sh monitor`와 `bash tests/monitor_outage.sh`를 순서대로 실행한다. DB와 drift를 실제 중단한 뒤 API 503, 알림 수신, 서비스 재개, 알림 해제, API 200을 검사한다. 평소 사용 중인 환경에서는 실행하지 않는다.
- CI는 데모 전용 환경에서 18개 쿼리와 처음 보는 분을 위한 안내, 정상·장애·복구 화면을 검증한다. Actions의 grafana-screens에서 화면을 확인할 수 있다. `bash stockpulse.sh monitor down`은 해당 프로젝트를 종료하고 볼륨을 보존한다.
