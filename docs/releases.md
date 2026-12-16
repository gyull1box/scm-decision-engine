# GHCR 이미지 배포 및 롤백

Linux 또는 WSL Ubuntu, Python 3.10 이상, Docker Engine과 Compose v2가 필요하다. 명령은 저장소 루트에서 실행한다. 대상은 합성 데이터가 있는 전용 프로젝트 `stockpulse-release`다. 운영 DB나 기존 데모와 포트·볼륨을 공유하지 않는다.

## 게시와 검증

1. GitHub Actions에서 **StockPulse CI/CD → Run workflow**를 열고 main에서 publish를 켠다. 첫 게시에는 previous_digest를 비워 둔다. 다음 게시부터는 직전 정상 버전의 `sha256:…`을 입력해야 별도 러너의 롤백 검증까지 실행된다. 일반 push와 PR에서는 게시하지 않는다.
2. 두 검증 작업이 성공하면 Release gate가 이미지 ID를 확인한다. 게시 작업만 packages 쓰기 권한을 받는다. 테스트한 Docker 아카이브를 로드해 ID를 대조하고 `ghcr.io/gyull1box/scm-decision-engine:sha-<전체 커밋 SHA>`로 게시한다. 새로 빌드하지 않는다.
3. 게시 작업 요약에서 **레지스트리 다이제스트**를 복사한다. Git 커밋, 로컬 이미지 ID와 구분한다. 같은 커밋을 다시 게시하면 태그가 가리키는 이미지가 달라질 수 있다. 검증 이력에는 다이제스트를 사용한다.
4. 직전 버전을 지정한 경우 읽기 권한만 가진 새 러너에서 이전 버전과 후보를 순서대로 pull한다. 두 버전은 이미지 ID가 달라야 한다. 후보의 OCI revision은 워크플로 커밋과 대조한다. GHCR 로그아웃 후 이전 버전을 로컬 캐시에서 복구한다. 세 단계 모두 10개 서비스의 상태와 6개 앱 컨테이너의 이미지 ID, 통합 테스트 3개를 확인한다. PostgreSQL 컨테이너 ID와 권고·재학습 레코드의 건수 및 해시가 유지돼야 한다.
5. 게시 뒤 롤백 훈련에서 실패하면 레지스트리의 후보가 남을 수 있다. 전체 실행이 성공한 다이제스트만 다음 배포 기준으로 사용한다. 러너는 검증 종료 후 정리되며 외부 운영 서버를 변경하지 않는다.

## 독립 호스트에서 실행

비공개 패키지는 접근 권한이 있는 계정과 읽기 전용 패키지 토큰으로 Docker에 로그인한다. 공개 읽기가 가능하거나 이미 로그인했다면 로그인 단계는 건너뛴다. 자격 증명을 Git이나 Compose 파일에 넣지 않는다.

```bash
read -rp "GitHub user: " gh_user
read -rsp "GHCR read token: " gh_token
printf '%s' "$gh_token" | docker login ghcr.io -u "$gh_user" --password-stdin
unset gh_token
```

```bash
# 2026-12-16에 검증한 기준 버전 e3fa4a4와 후보 e385172
previous=sha256:83ac9c31b4a15cf87ea3524da881ffbff329f1449b1e9c7a2337685c31fe2e5a
candidate=sha256:38e72138cb3100b7f9b2266c49cdd5880abdc06fbfd0fd80cfdfe86362932657
python3 -m ci.release deploy "$previous"
python3 -m ci.release deploy "$candidate"
python3 -m ci.release status
python3 -m ci.release rollback
python3 -m ci.release status
```

단일 버전 기동에는 해당 다이제스트로 deploy 한 번만 실행한다. 두 번째로 서로 다른 버전이 성공한 뒤부터 rollback을 사용할 수 있다. 성공한 롤백도 현재와 직전 버전을 교환하므로 연달아 실행하면 다시 후보가 된다.

[Streamlit](http://127.0.0.1:51850) · [API](http://127.0.0.1:51800/docs) · [MLflow](http://127.0.0.1:51500) · [Grafana](http://127.0.0.1:51300) · [Prometheus](http://127.0.0.1:51990) · [Alertmanager](http://127.0.0.1:51993)

## 장애 대응과 범위

- `.local/stockpulse-release/`에 전용 자격 증명과 배포 상태를 보관한다. 프로젝트 잠금으로 동시 실행을 막고 검증 성공 후에만 상태 파일을 교체한다. 호스트와 볼륨을 옮길 때 이 디렉터리도 안전하게 보존한다.
- pull 실패 시 기존 서비스를 유지한다. 캐시된 이전 이미지가 없으면 전환하지 않는다. 교체 후 기동·검증 실패 시 직전 정상 이미지 재기동을 시도하고, 복구에 성공해도 실패 종료 코드를 반환한다. 최초 배포에는 자동 복구 대상이 없다. 강제 종료나 복구 실패 시 status와 컨테이너 상태를 비교하고 마지막 정상 다이제스트로 재배포한다.
- `python3 -m ci.release down`은 전용 스택을 종료하고 볼륨과 배포 기록을 남긴다. 이전 이미지를 정리하면 네트워크 없이 복구할 수 없으므로 롤백 기간 중 이미지 삭제를 피한다.
- 롤백 대상은 앱 이미지다. Compose 재기동 중 잠시 서비스가 끊길 수 있다. DB 스키마·데이터, 모델 별칭, 외부 발주 요청과 호스트의 모니터링 설정은 되돌리지 않는다. 호환되지 않는 스키마 변경에는 별도 백업·마이그레이션 계획이 필요하다.
