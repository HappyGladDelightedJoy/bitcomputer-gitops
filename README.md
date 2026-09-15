# bitcomputer-gitops

BitComputer EMR 의 쿠버네티스 매니페스트. **Argo CD 가 이 레포를 본다** — Argo CD 는
클러스터 안이 아니라 **EKS Capability(AWS 관리형)** 로 돌고, CodeConnections 로 이
레포를 읽는다(2026-09-04. `argocd/README.md` "왜 관리형인가").

설계 근거는 앱 레포의 `Docs/09`~`13` 과 infra 레포
`docs/2026-09-03-prod-layers-design.md`(prod 구축 계약)에 있다.

---

## 왜 앱 소스와 분리하나

**봇이 하루에 수십 번 태그 커밋을 쌓는다.** 앱 소스 이력에 섞이면 리뷰가
불가능해진다. Argo CD 가 읽는 범위도 매니페스트로 좁힐 수 있다.

**분리의 실체는 디렉터리가 아니라 크리덴셜이다.**

```
앱 CI       레지스트리 write + 이 레포 write.  클러스터 접근 불가
인프라 CI    AWS OIDC.                        레지스트리 접근 불가
이 레포      권한 없음. 관리형 Argo CD 가 CodeConnections 로 읽기만 한다
```

**앱 CI 워크플로에 `kubectl` 도 kubeconfig 도 넣지 않는다.** 클러스터에 닿는 것은
ArgoCD 뿐이다.

---

## 구조

kustomize overlay 뼈대(`apps/` `overlays/`)는 걷어냈다. 이제 이 레포가 배포하는
것은 Helm 차트 하나(`charts/bitcomputer`)와, 그 차트를 설치하기 전에 클러스터에
있어야 하는 플랫폼 컴포넌트들이다.

```
charts/bitcomputer/          BitComputer 앱 전체를 담은 Helm 차트
  Chart.yaml
  values.yaml                 기본값 = prod 목표 형상
  values-gcp-dr.yaml            GCP 3-tier DR (AI 없음)
  templates/
    _helpers.tpl               이름·라벨 헬퍼
    _app.tpl                   앱 하나를 렌더하는 define
    apps.yaml                  .Values.apps 순회
    configmap.yaml
    externalsecret.yaml
    storage.yaml
    arangodb.yaml
    gateway.yaml
    targetgroups.yaml
    seed-jobs.yaml
    serviceaccounts.yaml
envs/prod/values.yaml         테라폼 output 값 + 이미지 태그. ArgoCD multi-source 가 읽는다
platform/                     클러스터 플랫폼 컴포넌트 중 raw 매니페스트(Gateway API CRD·
                               ClusterSecretStore·Karpenter NodePool·ECR 자격증명 CronJob)
argocd/                       app-of-apps + 각 Application 정의
bootstrap/                    손으로 한 번 적용하는 셋: cluster secret · AppProject · root-app
scripts/                      mirror-images.sh · check-mirror-versions.sh · check-chart-release.sh
.github/workflows/chart.yml   lint · template · kubeconform · 릴리스 일관성, main 병합 시 태그 생성과 차트 발행
README.md                     이 파일
```

---

## 구축 순서

설계 문서(`bitcomputer-infra` 레포 `docs/2026-09-03-prod-layers-design.md`)
3절을 그대로 옮긴다. infra 레포와 번갈아 가며 진행한다.

```
1  infra 00-bootstrap apply            ECR 미러 저장소 · gitops OIDC 역할
2  scripts/mirror-images.sh            인터넷 있는 곳에서
3  infra environments/prod apply       10·15·20·30·40(bastion)      enable_karpenter=false
4  eksctl create cluster -f eksctl/cluster-prod.yaml   (서브넷 id 채운 뒤)
5  infra environments/prod apply       enable_karpenter=true         45
6  envs/prod/values.yaml 에 output 값 · 시크릿 emr-platform/prod/app 을 Secrets Manager 에 손으로
7  Identity Center · CodeConnections 승인 → eksctl create capability(Argo CD) → infra enable_argocd_cluster_access=true
   → kubectl apply bootstrap/{cluster-in-cluster,appproject-default,root-app}.yaml
8  차트 버전을 올린 PR 이 병합되면 CI 가 chart-v* 태그를 만들고 ECR 에 발행한다
9  ALB 생김 → infra apply enable_cloudfront=true alb_arn=…
```

**6번이 이 레포와 infra 레포의 접점이다.** `envs/prod/values.yaml` 의 각 키
옆에 그 값이 어느 테라폼 output 에서 오는지 주석으로 적어 두었다 - 값을
채울 때 그 주석을 그대로 따라가면 된다.

---

## 차트 검증

```bash
helm lint charts/bitcomputer
helm lint charts/bitcomputer -f charts/bitcomputer/values-gcp-dr.yaml
helm template t charts/bitcomputer > prod-render.yaml
bash scripts/check-chart-release.sh
```

### 차트를 고칠 때

**같은 PR 에서 두 값을 함께 올린다.** `charts/bitcomputer/Chart.yaml` 의
`version` 과 `argocd/platform-bitcomputer.yaml` 의 차트 `targetRevision`.
`scripts/check-chart-release.sh` 가 CI 에서 둘의 일치를 강제하고, 차트를
고쳤는데 이미 발행된 버전을 그대로 둔 PR 도 막는다(ECR 저장소가 IMMUTABLE 이라
같은 버전을 덮어쓸 수 없다).

**태그는 사람이 만들지 않는다.** 병합되면 `chart.yml` 의 publish 잡이
`chart-v<version>` 태그를 만들고 그 자리에서 ECR 에 발행한다. 태그 생성과 발행을
같은 잡에 둔 이유는 `GITHUB_TOKEN` 으로 만든 태그가 다른 워크플로를 트리거하지
않기 때문이다(재귀 방지) - 태그만 만들고 발행을 태그 트리거에 맡기면 차트가
영원히 안 올라간다. 발행이 끝난 뒤에 태그를 만드는 순서도 같은 이유다.

`chart-v*` 태그를 손으로 미는 예전 방식도 그대로 동작한다. 그때는 태그 번호와
`Chart.yaml` version 이 다르면 막힌다.

**이미지 태그만 바꿀 때는 차트 버전을 올리지 않는다.** Argo CD 가 차트는 ECR 에서
버전 고정으로, 값은 git main 에서 읽는다(`argocd/platform-bitcomputer.yaml` 의
소스 둘). `envs/prod/values.yaml` 만 바꾸면 그대로 반영된다.

차트는 2026-09-01~03 EKS PoC 에서 실제로 돌린 매니페스트를 옮긴 것이다. PoC
클러스터와 그 매니페스트(`poc/`, `values-poc.yaml`)는 검증을 마치고 지웠다.
PoC 형상과 의도적으로 다른 점만 남긴다.

| 다른 점 | 이유 |
|---|---|
| `Namespace` 가 차트에 없다 | 차트는 네임스페이스를 만들지 않는다 - `helm install -n bitcomputer --create-namespace` 또는 ArgoCD 의 `CreateNamespace=true` 가 만든다 |
| `HorizontalPodAutoscaler` 8개 | PoC 는 고정 replicas 였다. 설계 문서 0 절 "파드 스케일 - HPA CPU 70%" |
| `xray-storage` 가 gp3(RWO) 가 아니라 efs(RWX) 다 | xraygraph 를 2개까지 늘리려는 설계 결정. `storage.yaml` 주석 참고 |
| 모든 자원에 `app.kubernetes.io/part-of` `app.kubernetes.io/managed-by` 라벨이 붙는다 | `app.kubernetes.io/name` 은 selector 라 그대로 두고(불변 필드), 나머지 라벨만 늘렸다 - `_helpers.tpl` 참고 |
| `ServiceAccount llm-gateway` 를 차트가 만든다 | PoC 는 eksctl 이 만든 SA 를 썼다. prod 는 `envs/prod/values.yaml` 의 roleArn 을 annotation 에 건다 |

---

## 경로 → 이미지 매핑이 1:1 이 아니다

| 앱 레포 경로 | 이미지 | Deployment |
|---|---|---|
| `apps/api` | `spring-boot` | spring-boot |
| `apps/web` | `frontend` | frontend |
| `services/prescription` | **`prescription`** | **prescription-api, certificate-api** |
| `services/llm-gateway` | `llm-gateway` | llm-gateway |
| `services/validation-agent` | `validation-agent` | validation-agent |
| `services/xray-rag` | `xraygraph` | xraygraph |
| `services/radiology-legacy` | `flask-radiology` | flask-radiology |

**이미지 7개, Deployment(+ArangoDB) 9개다.**

`prescription-api` 와 `certificate-api` 는 **같은 이미지에 `command` 만 다르다**
(`values.yaml` 의 `apps.prescription-api` / `apps.certificate-api` 참고).
**이걸 이미지 둘로 나누면 한쪽이 조용히 낡는다.**

---

## AI 스위치 하나로 DR 형상이 된다

`ai.enabled: false`(`values-gcp-dr.yaml`) 면 `apps.yaml` 이 `ai: true` 가 붙은
7개 앱(llm-gateway·prescription-api·certificate-api·validation-agent·
xraygraph·flask-radiology, 그리고 arangodb.yaml·gateway.yaml·targetgroups.yaml
전체)을 건너뛴다. 남는 Deployment 는 `spring-boot` `frontend` 둘뿐이다.

```
spring-boot   SPRING_PROFILES_ACTIVE=prod,dr   →  AI 엔드포인트 503,
                                                  RabbitMQ·ArangoDB 배선 비활성
frontend      설정 없음                        →  AI 버튼은 그대로 보이고,
                                                  누르면 서버가 503 과 문구로 답한다
```

**프론트 이미지에 빌드 인자가 없다.** API 는 상대 경로로 부르고, AI 유무는
서버가 알린다. AWS·GCP·로컬이 같은 이미지를 쓴다 - 전제는 프론트와 API 가 같은
호스트명 아래 있는 것이다.

---

## 라우팅

Ingress 가 아니라 **Gateway API** 를 쓴다(`gateway.enabled: false` 인 DR 은
아예 없다 - GKE 는 이 ALB 컨트롤러가 없다).

```
/*           frontend         3000
/api/*       spring-boot      8080
/storage/*   xraygraph        8000   (ai.enabled 일 때만)
```

**`/storage/*` 를 빠뜨리면 안 된다.** `xraygraph` 는 브라우저가 직접 읽는 경로를
갖는다(히트맵 PNG). 빠지면 **분석은 되는데 이미지가 안 뜬다.**

나머지 다섯 서비스는 ClusterIP 로 클러스터 내부에서만 접근한다.

주의할 점.

- **AWS LB 컨트롤러 v3.5.0 이상**이라야 Gateway API 를 받는다(`platform/` 쪽)
- **CRD 를 따로 설치**한다. 쿠버네티스에 내장돼 있지 않다
- 인증서·스킴 같은 ALB 고유 설정은 `LoadBalancerConfiguration` CRD 로 붙인다
- 서비스별 헬스체크 경로는 `TargetGroupConfiguration` 으로 각각 지정한다
  (`targetgroups.yaml`) - 기본 `/` 로 두면 spring-boot 는 401, xraygraph 는
  404 를 내 타깃이 계속 unhealthy 로 남는다

---

## 노드 그룹

| 그룹 | 워크로드 |
|---|---|
| `system` | eksctl 관리형 노드그룹(`t3.medium` 1~2). 컨트롤러류 (Argo CD 는 클러스터 밖) |
| `general` | Karpenter. frontend·spring-boot·경량 API 4개·ArangoDB |
| `ai` | Karpenter(`c6i.xlarge`, taint `workload=ai`). xraygraph·flask-radiology |

`apps.<name>.nodeGroup` 이 `ai` 면 `_app.tpl` 이 nodeSelector 와 toleration 을
같이 붙인다. Karpenter NodePool 이 그 라벨을 단다(infra 레포
`modules/45-karpenter`).

---

## 적재 Job

**CI 에 클러스터 크리덴셜을 주지 않으려고 적재도 GitOps 로 돈다.** `seed-jobs.yaml`
의 `seed-data`·`seed-xray` 는 **훅이 아니라 일반 Job** 이고 이름에 이미지 태그가
붙는다(`seed-data-sha-abc1234`). 태그가 바뀌면 새 Job, 옛 Job 은 prune. 관리형
Argo CD 의 sync 타임아웃(120초 고정)이 훅 Job 을 매번 끊기 때문이다(2026-09-04).
sync-wave 5 라 앱·ArangoDB 가 Healthy 가 된 뒤 돈다.

`seed-xray` 는 이름 끝에 8자 설정 해시가 하나 더 붙는다
(`seed-xray-sha-abc1234-a1b2c3d4`) - xraygraph 의 모델 로더(initContainers)·
스토리지(volumes)나 seed 결과를 바꾸는 ConfigMap 키가 바뀌어도 이미지 태그는
그대로일 수 있어서다. 운영 중 Job 을 찾을 때 태그만 보고 접두 매칭하면 된다.

**멱등이다.** 이미 들어 있으면 건너뛰고 0 으로 끝난다. 부분 적재 상태면 실패로
끝낸다 - "조금 들어갔다" 를 성공으로 보고하면 화면은 도는데 데이터가 비는
상태가 만들어진다.

**적재 Job 과 런타임 파드가 같은 ConfigMap 을 본다.** `USE_PSPNET_ROI` 가
코드와 배포 설정 양쪽에 기본값을 갖는데, 적재 스크립트가 그 설정을 거치지 않아
저장 코퍼스와 질의가 서로 다른 기준 위에 놓였는데 양쪽 다 정상으로 보인 적이
있다.

---

## 배포 전 확인

- [ ] 앱 CI 워크플로에 `kubectl` / kubeconfig / AWS 크리덴셜이 없다
- [ ] `helm template` 결과에 `latest` 태그를 참조하는 이미지가 없다
      (`bitcomputer.image` 헬퍼가 막지만, values 파일에 새 이미지를 추가할 때
      다시 확인한다)
- [ ] `/storage/*` HTTPRoute 가 있다(`ai.enabled: true` 일 때)
- [ ] 적재 Job 과 런타임 파드가 같은 ConfigMap 을 본다
- [ ] StorageClass 가 붙이는 태그(`Backup=true`)와 AWS Backup selection 조건이 같다
- [ ] Spring Service 이름이 `spring-boot` 이다(프론트 rewrite 목적지가 이 이름이다)
- [ ] 프론트 Deployment 에 `NEXT_PUBLIC_*` 환경변수가 없다
- [ ] `envs/prod/values.yaml` 의 `REPLACE-` 자리표시자가 전부 채워졌다

---

## 미러 이미지 갱신 (2026-09-04 확정)

`emr/mirror/*` 는 업스트림 패치를 자동으로 따라오지 않는다. NAT 가 없어 클러스터는
영원히 미러만 본다.

```
책임      이 레포(gitops). 미러 목록과 Application 의 버전을 둘 다 쥔 쪽
주기      월 1회 점검 + 컴포넌트(Karpenter · LB 컨트롤러 · ESO · ArangoDB)
          보안 공지가 나오면 즉시
감지      ECR registry enhanced scanning(Inspector 지속 스캔) - infra 00-bootstrap/60-ecr-scanning.tf.
          push 시점만 보는 scan-on-push 로는 이미 올라간 미러의 새 CVE 를 못 잡는다
버전      scripts/mirror-images.sh 상단 변수 한 곳. argocd/platform-*.yaml 의
          targetRevision·tag 와 같아야 하고 scripts/check-mirror-versions.sh 가 CI 에서 대조한다
```

갱신 절차:

```
1  mirror-images.sh 상단 변수를 새 버전으로
2  인터넷 있는 곳에서 mirror-images.sh 실행 (IMMUTABLE 이라 새 태그만 올라간다)
3  argocd/platform-<이름>.yaml 의 targetRevision · image.tag 를 같은 값으로
4  PR → CI 의 "미러 버전 대조" 통과 → 병합 → ArgoCD 가 새 버전으로 sync
5  옛 태그는 ECR 에 남긴다 - 롤백은 3 을 되돌리는 커밋 하나
```
