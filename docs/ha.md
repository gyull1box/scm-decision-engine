# Nginx와 Keepalived의 VIP 장애 전환 실험

## 어떤 장애를 견디는가

세 개의 Linux 커널을 QEMU 소프트웨어 가상화로 실행한다. edge-11과 edge-12는 각각 Nginx와 Keepalived를 실행한다. 세 번째 게스트는 VIP로만 요청을 연결한다. 클라이언트가 장애를 감지해 다른 IP를 선택하는 코드는 없다. 두 노드 모두 BACKUP으로 시작한다. VRRP 단방향 전송 대상은 상대 게스트 하나이고 광고 주기는 1초다. `nopreempt`로 복구된 노드가 서비스 중인 노드로부터 VIP를 다시 가져가지 않도록 한다.

```mermaid
flowchart LR
  P[HTTP 측정기] --> C[클라이언트 VM]
  C --> V[VIP 192.168.77.100]
  V -->|한 번에 한 노드| A[edge-11]
  V -.->|장애 시 인계| B[edge-12]
  A <-->|VRRP| B
  A --> S[Blue / Green API 및 Streamlit]
  B --> S
  S --> D[(공유 PostgreSQL)]
```

- 두 게스트는 전용 가상 LAN을 통해 VRRP와 ARP를 교환한다. 게스트의 로컬 Nginx 응답을 1초 간격으로 검사한다. 1회 실패 시 FAULT로 전환하고 연속 2회 성공하면 복귀한다. 두 노드가 공유하는 DB 장애를 VIP 이동으로 해결하려 하지 않는다.
- 기존 배포 코드가 검증을 마친 설정만 별도 파일로 공개한다. 게스트가 약 1초 간격으로 이를 읽어 Docker 서비스 이름을 IP로 변환한 설정을 받고, 변경 시 `nginx -t` 후 reload한다. 두 게스트의 적용 시점은 다를 수 있다. 배포 시 VIP의 동기화 완료를 별도로 확인한다.
- `X-HA-Node`는 VIP를 처리한 프록시, `X-SP-Route`는 Blue-Green 주 슬롯이다. VIP에서 앱으로 가는 경로는 기존 단일 프록시를 거치지 않는다. Streamlit 내부 API 호출은 여전히 기존 `bg-edge`를 사용한다.
- 단일 WSL 호스트에 게스트 3대가 함께 있다. 물리 서버 장애, 클라이언트 VM 또는 가상 스위치 장애, 네트워크 분할, DB·스토리지 장애를 견디는 구성은 아니다. 실제 배포에서는 서로 다른 장애 도메인에 두 프록시를 배치하고 VIP 이동 및 중복 소유 방지, 상태 저장 계층의 복구를 별도로 검증해야 한다.

## 로컬 재현

기존 [Blue-Green 데모](bluegreen.md)의 두 슬롯이 모두 정상이어야 한다. Linux 호스트의 해당 배포 디렉터리에서 실행한다. 호스트의 KVM, TUN, Docker 소켓을 컨테이너에 제공하지 않는다. Docker 네트워크는 `stockpulse-release_default`를 사용한다.

```bash
export HA_CONF="$PWD/.local/stockpulse-release/bluegreen/ha"
python3 -c 'from ci.bluegreen import CONF, publish_route; publish_route((CONF/"default.conf").read_text())'
docker compose -f ha/compose.yml up --build -d --wait --wait-timeout 240
curl -i http://127.0.0.1:53800/health/ready
curl -i http://127.0.0.1:53850/_stcore/health
python3 -m ha.check_routes
docker compose -f ha/compose.yml exec -T lab python3 -u drill.py
```

`ha.check_routes`는 HA 전용 설정에서 반대 슬롯으로 바꿔 양쪽 게스트와 VIP를 검사하고 원래 설정을 복구한다. `drill.py`는 실제로 활성 게스트의 Nginx를 종료하고, 복구 후 새 활성 게스트의 QEMU 프로세스를 강제 종료한다. 실거래용으로 사용하지 않는다. 종료 후 게스트를 다시 시작하고 대기 상태 복귀를 검사한다.

```bash
mkdir -p .local/ha-results
for f in node11.log node12.log node13.log stop.json poweroff.json; do
  docker compose -f ha/compose.yml exec -T lab cat "/tmp/$f" > ".local/ha-results/$f"
done
# 실험 종료 시 HA 전용 프로젝트만 정리
docker compose -f ha/compose.yml down
```

GitHub Actions에서 독립 재현하려면 `gh workflow run ha.yml --ref main`을 실행한다. 공개 저장소의 호스팅 러너에서 GHCR의 검증된 두 다이제스트를 읽고 데모 DB, 두 슬롯, 게스트를 새로 만든다. 실패 시에도 가능한 로그를 `failover-evidence` 아티팩트에 수집한다.

## 계측 및 한계

시나리오당 12초간 각 경로에 200ms 간격으로 60회씩 새 연결을 보낸다. 약 2초 시점에 장애를 주입한다. 요청의 소켓 타임아웃은 1초이며 재시도하지 않는다. HTTP 200과 응답 본문, 노드 헤더를 검증한다. 장애 후 마지막 5개 표본이 모두 상대 노드에서 성공해야 한다.

- **복구 시간**은 장애 명령 직전부터 이후에 시작한 요청 중 상대 노드의 첫 성공 응답 완료까지 측정한다. 감지, VIP 이동, 요청 주기와 응답 지연이 포함된다.
- **최대 성공 응답 간격**은 성공한 응답의 완료 시각을 정렬해 인접한 두 값의 차이 중 최댓값을 구한다. 명령 직후에도 기존 노드에서 진행 중이던 요청이 성공할 수 있다.
- [요청 기록](ha-requests.tsv)의 시각은 장애 명령 기준 상대 밀리초다. 음수는 주입 전이다. [VRRP 로그](ha-vrrp.log.txt)는 게스트별 상태와 재부팅 근거를 보여준다. 단일 실험으로 SLA나 연간 가용성을 추정하지 않는다. 발주 쓰기, WebSocket 세션, 실제 물리 장비의 장애 시간은 측정하지 않았다.

[첫 실험](https://github.com/gyull1box/scm-decision-engine/actions/runs/49743258036)에서 안정적인 인계 여부를 확인하지 못했다. 로컬 로그에서 게스트 커널에 `af_packet`이 없어 Keepalived의 gratuitous ARP 초기화가 실패한 것을 확인했다. VIP를 인계하더라도 클라이언트가 이전 MAC 주소로 요청할 수 있다. 부팅 이미지에 모듈을 넣고 두 장애를 다시 주입했다. 전환 판정에는 VRRP 상태와 클라이언트 응답을 함께 사용한다.

## GitHub 호스팅 러너의 독립 재현

[2026-12-16 재검증](https://github.com/gyull1box/scm-decision-engine/actions/runs/49744188610/job/153239779912)은 6분 35초가 걸렸다. 아래는 아티팩트에서 다시 계산한 결과다. 로컬 WSL 수치와 합산하지 않았다.

| 장애 | API 실패 / 60건 | API 복구 | UI 실패 / 60건 | UI 복구 |
|---|---:|---:|---:|---:|
| Nginx 종료 | 6 | 1.336초 | 6 | 1.337초 |
| VM 종료 | 13 | 2.698초 | 13 | 2.698초 |
