# GCP Pilot Light GitOps

AWS root와 독립된 GCP 배포 경로다. `gcp/bootstrap/root-app.yaml`은 `gcp/argocd`만 읽는다. 앱은 `charts/emr-gcp-dr` 0.4.0을 AR OCI에서, 환경값은 Developer Connect Git proxy를 통해 이 저장소에서 읽는다.

체크인된 `emr-dr-example`과 반복 문자 digest는 **렌더 테스트 예시**다. 그대로 실제 클러스터에 적용하지 않는다. infra `gcp/scripts/gitops.py render`로 해당 계정의 Terraform output과 검증한 release를 입력해 생성하고 같은 경로에 반영한다. 기본 `appEnabled=false`다. 테스트 fixture는 운영 환경값과 별도다.

| 경로 | 역할 |
|---|---|
| charts/emr-gcp-dr | frontend·Spring, SQL proxy, Redis TLS, ESO 앱 시크릿, Filestore PV/PVC, GKE Gateway/HTTPRoute, 정적 경로 Cloud CDN, HPA/PDB |
| envs/gcp-dr/values.yaml | 배포 이미지 digest·GCP 연결값·앱 활성화 여부 |
| gcp/bootstrap | GCP AppProjects, ESO가 갱신하는 Git/OCI 인증, root Application |
| gcp/argocd | 앱과 ESO Applications |
| platform/gcp | 초기 Argo/ESO Helm values |
| gcp/artifacts.json | Argo·Redis·ESO·SQL proxy 이미지 digest와 upstream chart checksum |
| gcp/scripts/publish.py | 차트 준비, 내용 비교, immutable 게시·재조회 |

`emr-images`에는 frontend/spring-boot, `emr-mirror`에는 argocd/argocd-redis/external-secrets/cloud-sql-proxy, `emr-charts`에는 emr-gcp-dr/argo-cd/external-secrets가 들어간다. 새 AR 저장소를 더 만들지 않는다. 모두 linux/amd64 기준이다. ARM 노드 도입 시 별도 multiarch 검증이 필요하다.

Cloud CDN은 Gateway가 만드는 글로벌 외부 Application Load Balancer에 `GCPHTTPFilter`를 연결한다. `/_next/static/`만 캐시하며 `/api`와 동적 페이지는 캐시하지 않는다. 이 기능 때문에 실제 master/node는 `1.35.2-gke.1751000` 이상이어야 한다.

GitOps `GCP GitOps artifacts` workflow는 PR/main에서 별도 검사하고, **main에서 수동 dispatch의 publish=true**일 때만 WIF로 게시한다. 기존 AWS chart.yml/mirror.yml, 차트 버전/대상 revision, 배포 흐름은 바꾸지 않는다. gcp 변경은 AWS workflow의 넓은 paths 필터에도 걸려 기존 AWS 검사가 함께 실행될 수 있으나 GCP 검사를 AWS publish의 새 needs로 추가하지 않았다.

게시 전에 API connection/GSA/WIF와 Environment `gcp-dr` main 제한, `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_PUBLISH_SERVICE_ACCOUNT`, `GCP_PROJECT_ID`, `GCP_REGION`, `GCP_CHARTS_REPOSITORY`, `GCP_MIRROR_REPOSITORY` variables를 준비한다. long-lived service account key는 사용하지 않는다.

```sh
python -m pip install PyYAML==6.0.3
python gcp/scripts/publish.py prepare --output build/gcp-charts
export ARGOCD_CHART_PATH="$PWD/build/gcp-charts/argo-cd-10.9.2.tgz"
export ESO_CHART_PATH="$PWD/build/gcp-charts/external-secrets-2.10.0.tgz"
python -m unittest discover -s gcp/tests -v
```

prepare는 인터넷 있는 개발 PC/CI에서 실행한다. 게시 script의 publish 모드는 해당 AR writer로 gcloud/crane 인증한 PC에서만 사용한다. 기존 immutable 태그가 다른 digest/차트 내용이면 실패하며 버전을 올려야 한다. chart package의 gzip/tar 시간 차이만 있으면 내부 파일 내용으로 재사용을 판정한다.

배포 순서: 플랫폼/앱 이미지·차트 게시 → digest 포함 values 검토 → 사람 병합 → Argo 동기화. 공개 Github 직접 접근·ECR 다운로드를 GKE에 요구하지 않는다. PR을 닫으면 main/실행 환경은 변하지 않는다. 자동 PR·merge·DB 승격·DNS 전환은 이 workflow에서 하지 않는다.

엄격한 Pilot Light에는 GKE·Argo·ESO가 존재하지 않는다. DR 선언 후 infra activation 1차 apply로 Bastion과 기반 리소스를 만들고, Bastion에서 GKE를 생성한 뒤 Workload Identity 2차 apply와 GitOps bootstrap을 실행한다. `appEnabled=true`는 live DB primary/write authority 확인 후 만든 activation values로만 변경한다. 앱 스위치가 실제 DR 전환 결정이나 DNS 변경을 대신하지 않는다. failback 뒤에는 앱 비활성화와 데이터 보존·무트래픽을 확인하고 GKE를 삭제한다.

기존 Helm release `emr-dr`/namespace `bitcomputer`/PV/PVC 이름을 유지했다. Argo resource tracking은 annotation으로 설정했다. 기존 Helm 배포 인수 때 `helm uninstall`을 하지 않고, 이후 같은 앱/ESO를 Helm과 Argo가 동시에 변경하지 않는다. Argo 자체는 Bastion의 bootstrap/upgrade 절차로 관리한다.

자세한 구축·UI·failover/failback 절차는 infra 브랜치의 `gcp/docs/gitops-pilot-light.md`, `gcp/docs/failover-failback-poc.md`를 따른다.
