# bitcomputer-gitops

BitComputer EMR 의 쿠버네티스 매니페스트. **ArgoCD 가 이 레포를 본다.**

설계 근거는 앱 레포의 `Docs/09`~`13` 과 infra 레포
`docs/2026-09-03-prod-layers-design.md`(prod 구축 계약)에 있다.

---

## 왜 앱 소스와 분리하나

**봇이 하루에 수십 번 태그 커밋을 쌓는다.** 앱 소스 이력에 섞이면 리뷰가
불가능해진다. ArgoCD deploy key 범위도 매니페스트로 좁힐 수 있다.

**분리의 실체는 디렉터리가 아니라 크리덴셜이다.**

```
앱 CI       레지스트리 write + 이 레포 write.  클러스터 접근 불가
인프라 CI    AWS OIDC.                        레지스트리 접근 불가
이 레포      권한 없음. ArgoCD 가 read-only deploy key 로 pull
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
  values-poc.yaml              지금 클러스터를 그대로 재현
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
platform/                     클러스터 플랫폼 컴포넌트(Gateway API CRD·LBC·ESO·
                               metrics-server·Karpenter·ECR 자격증명 갱신). 별도 작업
argocd/                       app-of-apps + 각 Application 정의. 별도 작업
bootstrap/                    ArgoCD 자체를 손으로 한 번 설치하는 값·app-of-apps
scripts/                      mirror-images.sh 등 운영 스크립트. 별도 작업
.github/workflows/chart.yml   lint · template · kubeconform, 태그 push 시 차트 패키징
poc/                          2026-09-01~03 에 EKS 위에서 실제로 돌린 순수 매니페스트
README.md                     이 파일
```

**`platform/` `argocd/` `scripts/` 는 이 브랜치의 다른 작업 범위다.** 위 트리는
목표 형상 전체(설계 문서 2.1 절)를 보여주기 위해 적어 두었을 뿐, 지금 이
커밋에는 `charts/` `envs/` `.github/workflows/chart.yml` `poc/` 만 있다.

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
7  bastion 에서: helm install argocd(bootstrap/argocd-values.yaml) → bootstrap-argocd-ecr-secret.sh → kubectl apply argocd/root-app.yaml
8  chart-v0.1.0 태그 push → ECR 에 차트
9  ALB 생김 → infra apply enable_cloudfront=true alb_arn=…
```

**6번이 이 레포와 infra 레포의 접점이다.** `envs/prod/values.yaml` 의 각 키
옆에 그 값이 어느 테라폼 output 에서 오는지 주석으로 적어 두었다 - 값을
채울 때 그 주석을 그대로 따라가면 된다.

---

## 차트가 지금 클러스터와 같은 것을 렌더하는지 확인하는 법

```bash
helm lint charts/bitcomputer
helm lint charts/bitcomputer -f charts/bitcomputer/values-poc.yaml
helm lint charts/bitcomputer -f charts/bitcomputer/values-gcp-dr.yaml

helm template t charts/bitcomputer -f charts/bitcomputer/values-poc.yaml > poc-render.yaml
diff <(grep -E '^kind:|^  name:' poc-render.yaml | sort) \
     <(grep -E '^kind:|^  name:' poc/*.yaml | sort)
```

`values-poc.yaml` 렌더와 `poc/*.yaml` 은 리소스 종류·이름·이미지·포트·프로브·
볼륨이 같다. 다른 점은 의도한 것들이다.

| 다른 점 | 이유 |
|---|---|
| `Namespace` 가 차트에 없다 | 차트는 네임스페이스를 만들지 않는다 - `helm install -n bitcomputer --create-namespace` 또는 ArgoCD 의 `CreateNamespace=true` 가 만든다 |
| `HorizontalPodAutoscaler` 8개가 새로 생긴다 | poc 는 고정 replicas 였다. 설계 문서 0 절 "파드 스케일 - HPA CPU 70%" |
| `xray-storage` 가 gp3(RWO) 가 아니라 efs(RWX) 다 | xraygraph 를 2개까지 늘리려는 설계 결정. `storage.yaml` 주석 참고 |
| 모든 자원에 `app.kubernetes.io/part-of` `app.kubernetes.io/managed-by` 라벨이 붙는다 | `app.kubernetes.io/name` 은 selector 라 그대로 두고(불변 필드), 나머지 라벨만 늘렸다 - `_helpers.tpl` 참고 |
| `ServiceAccount llm-gateway` 가 없다(poc 렌더) | eksctl 이 이미 만들어 둔 것을 쓴다(`values-poc.yaml` 의 `serviceAccounts.llmGateway.create: false`) |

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
| `system` | eksctl 관리형 노드그룹(`t3.medium` 1~2). ArgoCD·컨트롤러류 |
| `general` | Karpenter. frontend·spring-boot·경량 API 4개·ArangoDB |
| `ai` | Karpenter(`c6i.xlarge`, taint `workload=ai`). xraygraph·flask-radiology |

`apps.<name>.nodeGroup` 이 `ai` 면 `_app.tpl` 이 nodeSelector 와 toleration 을
같이 붙인다. Karpenter NodePool 이 그 라벨을 단다(infra 레포
`modules/45-karpenter`).

---

## 적재 Job

**CI 에 클러스터 크리덴셜을 주지 않으려고 적재도 GitOps 로 돈다.** `seed-jobs.yaml`
의 `seed-data`·`seed-xray` 둘 다 `PostSync` 훅 + `BeforeHookCreation` 이다 -
재동기화할 때마다 예전 Job 을 지우고 새로 만든다.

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
