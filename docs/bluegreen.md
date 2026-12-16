# Nginx Blue-Green 배포 운영 가이드

## 대상과 전제

Linux 또는 WSL의 [온프렘 데모](onprem.md)가 실행 중이어야 한다. `stockpulse-release`의 합성 데이터, 자격 증명, Docker 네트워크를 공유한다. `stockpulse-bg`는 Nginx 1개와 API·Streamlit 각 2개만 실행한다. DB 초기화, 워커, MLflow, 스키마 변경은 별도 수명 주기를 갖는다. 두 앱 버전이 동일한 DB 스키마와 API 계약을 지원할 때 사용한다.

- [API](http://127.0.0.1:52800/docs)와 [Streamlit](http://127.0.0.1:52850)은 Nginx 진입점이다. 기존 51800·51850은 별도 데모의 직통 포트라 전환되지 않는다.
- 프로젝트는 로컬 루프백에만 바인딩한다. 기존 스택의 네트워크가 필요하므로 BG 프로젝트를 사용하는 동안 기존 네트워크와 볼륨을 삭제하지 않는다.
- 호스트에는 검토된 `ci/` 디렉터리가 필요하다. Docker 소켓은 러너와 공유하지 않는다. 배포 방식, 다이제스트, 장애 주입 여부를 호스트와 Actions 양쪽에서 일치시킨다.

## 빌드부터 배포까지

호스트의 저장소 루트에서 기준 버전을 읽는다. 최초 실행에는 기존 Compose 상태를 사용한다. 다음 배포부터는 Nginx 전용 상태에서 읽어야 한다.

```bash
state=.local/stockpulse-release/bluegreen/state.json
test -f "$state" || state=.local/stockpulse-release/state.json
baseline=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["current"])' "$state")
gh workflow run quality.yml -R gyull1box/scm-decision-engine --ref main \
  -f publish=true -f previous_digest="$baseline" -f onprem=true \
  -f blue_green=true -f onprem_drill=true
```

게시한 다이제스트를 확인하고 호스팅 러너의 롤백 검증이 끝날 무렵 다음 명령으로 일회성 러너를 준비한다. 일반 배포에서는 위의 `onprem_drill`을 false로 설정하고 아래의 마지막 인자 `"$baseline"`을 생략한다.

```bash
read -rp "Published digest: " candidate
bash ci/start-runner.sh --blue-green "$candidate" "$baseline"
curl -i http://127.0.0.1:52800/health/ready
curl -i http://127.0.0.1:52850/_stcore/health
cat .local/stockpulse-release/bluegreen/state.json
```

이미 검증한 다른 이미지를 재배포할 때는 `gh workflow run onprem.yml --ref main -f blue_green=true -f candidate="$candidate"`와 `bash ci/start-runner.sh --blue-green "$candidate"`를 사용한다. 이전 버전으로 수동 전환할 때는 상태 파일의 `previous` 다이제스트를 후보로 사용한다.

## 전환 판정

1. 배포 잠금을 획득하고 활성 슬롯을 확인한다. 활성 슬롯을 유지한 채 반대 슬롯에 GHCR 이미지를 준비하고 두 컨테이너의 Docker 헬스체크와 이미지 ID를 검사한다.
2. 설정 파일을 원자적으로 교체하고 `nginx -t` 후 graceful reload한다. Nginx 프로세스나 수신 포트를 교체하지 않는다. `X-SP-Route`는 설정상 주 슬롯이고 `X-SP-Upstream`은 응답 시도 주소 목록이다. 마지막 주소를 슬롯별 컨테이너 IP와 대조한다.
3. GET·HEAD는 연결 오류, 시간 초과, 502·503·504에서 대기 슬롯을 사용할 수 있다. 나머지 메서드에는 재시도를 끈다. 전환 후 약 5초간 주 슬롯의 실제 응답 주소와 본문을 반복 검사한다. 대기 슬롯이 200을 반환해도 주 슬롯이 비정상이면 기존 슬롯으로 설정을 복원한다.
4. 훈련에서는 전환 후 후보 API를 중지한다. 종료 상태와 경로 이상을 확인하고 이전 슬롯을 복원한다. PostgreSQL 컨테이너와 권고 4건·재학습 작업 1건의 해시를 비교한 뒤 정상 후보로 다시 전환한다. 일반 배포에서는 복구 후 실패로 종료한다.
5. 성공한 뒤에만 활성 다이제스트를 저장한다. 샘플은 호스트의 `.local/stockpulse-release/bluegreen/traffic.json`에 덮어쓴다. 배포가 끝나면 Nginx의 읽기 요청 대체 경로는 남고 배포 검사 루프는 종료된다.

## 측정 해석

호스트에서 인증된 `GET /dashboard/policies`와 Streamlit `GET /`를 별도 스레드로 목표 100ms 간격마다 호출한다. HTTP 200과 본문을 검사하고 시각은 단조 시계로 기록한다. 최대 성공 응답 간격은 연속 성공 응답 완료 시각의 차이다. 샘플 사이의 짧은 장애와 사용자가 체감하는 모든 중단을 배제할 수 없다.

쓰기는 중복 발주 방지를 위해 재전송하지 않는다. Streamlit WebSocket 업그레이드를 전달하지만 기존 세션의 메모리 상태 이전은 지원하지 않는다. 단일 호스트·Nginx 장애, 프로세스 강제 종료, DB 장애, 비호환 스키마는 별도 대응이 필요하다. 호스트 강제 종료 후에는 상태 파일과 실제 응답 헤더를 비교한 뒤 복구한다.
