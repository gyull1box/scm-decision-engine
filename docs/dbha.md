# PostgreSQL Primary 장애 훈련

[워크플로](../.github/workflows/dbha.yml) · [실행 결과](https://github.com/gyull1box/scm-decision-engine/actions/runs/49747412745) · [집계와 업무 테이블 해시](dbha-result.json) · [요청별 측정값](dbha-traffic.tsv)

## 연결 경로와 실패 처리

```mermaid
flowchart LR
  C[발주 조회] --> V[Keepalived VIP]
  V --> N[Nginx 게스트 2대]
  N --> BG[Blue / Green FastAPI]
  BG --> H[HAProxy writer]
  W[쓰기 측정기] --> H
  H --> P[Primary]
  P -->|동기| S[동기 대기 노드]
  P -->|비동기| R[추가 복제본]
  P --- E[Patroni / etcd 3대]
  S --- E
  R --- E
```

기존 [Blue-Green](../ci/bluegreen.yml)과 [프록시 HA](../ha/compose.yml) 구성에 [DB 전용 설정](../dbha/compose.yml)을 겹친다. 별도 Compose 프로젝트 `stockpulse-dbha`와 별도 네트워크·볼륨·자격 증명을 사용한다. 합성 데이터가 있는 일회성 환경이다. 기존 운영용 연결 문자열을 덮어쓰거나 기존 데이터를 옮기지 않는다.

- [Patroni](../dbha/patroni.yml)가 PostgreSQL 16 세 대의 역할을 관리한다. etcd는 3개 멤버로 구성하고 리더 잠금 TTL을 15초, 점검 주기를 2초로 설정했다. [동기 모드](https://patroni.readthedocs.io/en/latest/replication_modes.html)와 strict 옵션을 켜고 동기 대기 노드 1대를 요구한다. 동기 대기 노드를 확보하지 못하면 정상 쓰기가 지연될 수 있다.
- [HAProxy](../dbha/haproxy.cfg)는 500ms 간격으로 Patroni의 [Primary 상태](https://patroni.readthedocs.io/en/latest/rest_api.html)를 확인하고 연속 두 번의 결과로 라우팅을 변경한다. 실패한 서버의 기존 연결은 종료한다. API는 트랜잭션마다 writer에 연결한다. 네트워크 오류가 난 쓰기를 프록시가 대신 재시도하지 않는다.
- 승인 결과가 불명확하면 먼저 권고 ID로 현재 상태를 조회하고 동일 버전·요청 키·본문으로 재전송한다. 이 실험에서 같은 승인 요청을 전환 후 다시 전송해도 권고, 피드백, 발주 이벤트가 각각 한 건씩 유지됐다.

## 재현

권장 실행은 GitHub Actions의 **PostgreSQL HA drill**이다. 새 Ubuntu 러너에서 GHCR의 고정된 두 이미지를 내려받는다. 일반 push에서는 DB 강제 종료를 실행하지 않는다.

```bash
gh workflow run dbha.yml --ref main
```

로컬에서는 전용 Linux 호스트와 최신 Docker Compose v2가 필요하다. 병합 파일의 `!override` 처리를 지원해야 한다. 새로운 볼륨에서만 실행한다. 비공개 GHCR은 먼저 읽기 권한으로 로그인한다.

```bash
bash dbha/compose.sh config --quiet
bash dbha/compose.sh pull --policy always blue-api green-api
python3 -u -m dbha.run
bash dbha/compose.sh exec -T pg1 patronictl -c /etc/patroni.yml list
bash dbha/compose.sh stop
```

로컬의 결과는 `.local/dbha-evidence/`에 저장된다. `stop`은 볼륨을 보존한다. 기존 DB에서 다시 초기화하지 않고 새 GitHub 러너를 이용한다. 서비스 확인용 포트는 VIP API 54801, VIP UI 54851, 단일 프록시 API 54800, UI 54850이다. 최소한의 승인 픽스처만 주입하므로 전체 모델·재학습 데모와 구분한다.

## 검증 기준

1. 동기 복제본과 비동기 복제본이 모두 streaming인지 확인한다. 실제 앱의 마이그레이션을 적용하고 합성 수요로 권고를 생성한 뒤 별도 승인자 토큰으로 승인한다.
2. [측정기](../dbha/probe.py)가 HAProxy 경유 SQL 쓰기와 VIP 경유 승인 이력 조회를 각각 250ms 간격으로 160회 시도한다. 쓰기마다 고유 UUID와 해당 UUID로 계산한 검사용 값을 저장한다. 이 쓰기는 실제 발주를 반복하지 않는다.
3. [실행기](../dbha/run.py)는 전용 Compose 프로젝트명과 DB 서비스 레이블을 검사하고 현재 Primary 컨테이너에 SIGKILL을 보낸다. Docker의 종료 시각부터 이후 시작한 요청 중 첫 성공 완료까지 측정한다. 최대 성공 간격은 인접한 성공 응답의 완료 시각 차이다. 시간은 초 단위이며 TSV의 음수는 종료 전을 뜻한다.
4. 이전 Primary가 정지한 상태에서 성공 응답을 받은 모든 UUID와 값을 새 Primary에 대조한다. 응답이 불확실하지만 저장된 건은 별도로 집계한다. 권고·승인·아웃박스의 행 수와 해시를 승인 재전송 전후로 비교한다.
5. 이전 Primary를 재기동하고 동기 대기 노드였던 서버가 새 Primary인지 확인한다. 두 복제본의 streaming 상태와 세 서버의 업무 행 및 쓰기 원장 일치 여부를 검사한다. 권고 테이블 전체를 비교하는 방식은 작은 합성 데이터 실험에 한정한다.

단일 러너에서 DB 프로세스와 Patroni가 함께 멈추는 상황을 재현했다. HAProxy 자체의 장애, 디스크 유실, etcd 과반 상실, 물리 호스트 장애는 다루지 않는다. 내부망의 etcd와 Patroni는 데모용 구성이다. 운영 도입에는 별도 장애 도메인, 인증·암호화, 이중화된 접속 경로와 백업 복구 검증이 필요하다.
