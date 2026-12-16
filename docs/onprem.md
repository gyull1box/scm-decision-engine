# GitHub Actions에서 온프렘으로 배포하기

## 권한과 실행 경계

공개 저장소의 PR이나 일반 push는 GitHub 호스팅 러너에서만 검사한다. main의 수동 실행에서만 [온프렘 작업](../.github/workflows/onprem.yml)을 호출한다. 영구 러너는 설치하지 않는다. 호스트 관리자가 검토한 배포 코드와 허용할 다이제스트를 준비하고 일회성 JIT 러너를 등록한다. 한 작업이 끝나면 러너 컨테이너는 제거되고 서비스와 상태는 남는다.

- 호스트에는 Linux x86-64, Python 3.10 이상, Docker 및 Compose v2, 저장소 러너 등록 권한을 가진 GitHub CLI가 필요하다. 호스트가 GitHub와 GHCR에 HTTPS로 연결할 수 있어야 한다.
- [호스트 실행기](../ci/onprem.py)는 고정된 공식 러너 이미지를 사용한다. 호스트 디렉터리와 Docker 소켓을 공유하지 않고 Linux capabilities를 제거한다. 러너 작업은 checkout 없이 패키지 읽기 토큰과 요청을 전달한다. 호스트는 Docker exec로 요청을 읽고 승인한 두 다이제스트와 모드를 대조한다. 러너가 보낸 셸 명령을 실행하지 않는다.
- Docker 로그인 정보는 호스트 임시 디렉터리에 보관하고 작업 후 삭제한다. 러너 등록용 자격 증명은 컨테이너에 전달하지 않는다. 등록 설정이나 토큰을 출력하는 디버그 모드는 사용하지 않는다.
- 공개 저장소에서 러너 레이블만으로 접근을 통제할 수 없다. 신뢰할 수 있는 전용 VM과 분리된 네트워크를 사용하고 main과 워크플로 변경에 리뷰를 요구한다. 이 데모는 호스트의 합성 데이터 전용 프로젝트 `stockpulse-release`를 사용한다. 운영망이나 실거래 DB와 연결하지 않는다.

## 새 이미지 자동 배포

1. GitHub Actions의 **StockPulse CI/CD**에서 main을 선택하고 `publish`와 `onprem`을 켠다. `previous_digest`에는 검증된 이전 이미지를 지정한다. 세 입력 중 하나라도 빠지면 온프렘 작업은 실행되지 않는다.
2. Release gate 통과 후 게시 요약의 다이제스트를 확인한다. 신뢰하는 호스트의 저장소 루트에서 `bash ci/start-runner.sh "$candidate"`를 실행한다. `candidate`는 해당 다이제스트다. 호스팅 러너의 롤백 검증이 완료될 무렵 또는 온프렘 작업이 대기 중일 때 등록한다. 등록 후 요청 대기 한도는 약 12분이다.
3. 호스팅 러너의 롤백 검증을 통과하면 같은 다이제스트가 자동 전달된다. 이후 pull, 교체, 헬스체크, 스모크 테스트와 실패 시 복구는 자동이다. 기본값에서는 장애를 주입하지 않는다. 호스트의 버전 승인은 배포마다 한 번 필요하다.

### 신규 빌드부터 온프렘 장애 훈련까지 한 번에 실행

합성 데이터 전용 호스트에서만 사용한다. 실행 중 API가 중지된다. 배포 기록과 실행 중인 API 이미지가 같은지 먼저 확인한다. 발주 권고 4건과 재학습 작업 1건을 가진 데모가 필요하다.

```bash
python3 -m ci.release status
baseline=$(python3 -c 'import json; print(json.load(open(".local/stockpulse-release/state.json"))["current"])')
gh workflow run quality.yml -R gyull1box/scm-decision-engine --ref main \
  -f publish=true -f previous_digest="$baseline" -f onprem=true -f onprem_drill=true
```

위 실행의 게시 작업이 성공한 뒤 게시 요약에서 새 다이제스트를 확인한다. 호스팅 러너 검증이 끝날 때 같은 터미널에서 다음 명령을 실행한다. 별도 온프렘 워크플로를 시작할 필요가 없다.

```bash
read -rp "Published digest: " candidate
bash ci/start-runner.sh "$candidate" "$baseline"
python3 -m ci.release status
```

훈련 요청에는 호스트가 승인한 기준 버전과 후보 버전이 모두 일치해야 한다. 예상된 API 중지, 자동 복구, DB 보존, 정상 재배포를 모두 확인해야 성공한다. 일반 배포는 복구 후에도 처음 발생한 실패를 반환한다.

## 이미 게시한 두 이미지로 API 장애 재현

호스트의 검토된 저장소 루트에서 실행한다. 기존 배포 기록이 없거나 현재 버전이 지정한 기준 버전일 때만 훈련한다. 정상 완료 후 후보가 남으므로 반복하려면 먼저 현재 상태와 직전 버전을 확인하고 [롤백 절차](releases.md)를 따른다.

```bash
baseline=sha256:38e72138cb3100b7f9b2266c49cdd5880abdc06fbfd0fd80cfdfe86362932657
candidate=sha256:4c612ce240a1888ae7b6fb63a53ef69b1b619466dbe81020dc2740ec88165ed0
gh workflow run onprem.yml -R gyull1box/scm-decision-engine --ref main \
  -f candidate="$candidate" -f baseline="$baseline"
bash ci/start-runner.sh "$candidate" "$baseline"
python3 -m ci.release status
```

1. 기준 버전에서 10개 서비스의 상태, 앱 6개의 이미지 ID와 스모크 테스트 3개를 확인한다. PostgreSQL 컨테이너 ID, 발주 권고와 재학습 작업의 건수·해시를 기록한다.
2. 후보 버전의 Compose 기동 대기가 끝나면 해당 프로젝트의 API만 중지한다. 실제 후보 이미지가 `exited`로 확인돼야 예상 장애로 인정한다.
3. 배포 실패 처리기가 기존 캐시를 사용해 기준 버전을 복구한다. 복구 후 이미지와 헬스체크, 스모크 테스트, DB 기록과 배포 상태 파일까지 대조한다.
4. 훈련에서 예상 장애와 복구가 모두 확인된 경우에만 장애 없이 후보를 다시 배포한다. 일반 배포는 복구에 성공해도 원래 실패를 반환한다.

## 운영 시 한계

전환 중 서비스 중단이 가능하다. 최초 배포에는 롤백할 버전이 없다. pull 실패 시 기존 서비스를 유지하고 이전 캐시가 없으면 교체를 중단한다. 호스트 전원 장애나 강제 종료, 배포 완료 이후의 장애는 자동 복구 범위 밖이다. 이때는 `python3 -m ci.release status`와 [수동 복구 절차](releases.md)를 이용한다. DB 스키마와 MLflow 별칭은 별도로 복구한다. 요청 시간 초과나 호스트 중단 후에는 GitHub의 러너 목록과 호스트의 일회성 컨테이너 잔존 여부도 확인한다.
