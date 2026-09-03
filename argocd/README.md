# argocd/

app-of-apps 의 몸통. ArgoCD 가 `root` Application 을 통해 이 디렉터리 전체를
스스로 발견해 관리한다(자기 자신 포함). 손으로는 최초 1회
`bootstrap/root-app.yaml` 을 적용하는 것과, ArgoCD 자체를 `helm install` 하는
것만 한다.

## 손으로 하는 것 (bootstrap)

이 레포가 관리하지 않는, 그래서 사람이 순서대로 해야 하는 두 가지:

1. **ArgoCD 설치.** `bootstrap/argocd-values.yaml` 로 `helm install`. ArgoCD
   자신은 GitOps 대상이 될 수 없다 — 그것을 설치할 무언가가 먼저 있어야 하기
   때문이다.
2. **GitHub read-only deploy key.** ArgoCD 가 이 레포(`bitcomputer-gitops`)를
   읽으려면 repository credential 이 필요하다. GitHub 저장소 Settings → Deploy
   keys 에서 **read-only** 키를 만들고, 그 개인키를 ArgoCD repo secret 으로
   등록한다(예:
   `argocd repo add https://github.com/HappyGladDelightedJoy/bitcomputer-gitops.git --ssh-private-key-path <key>`
   또는 `kubectl create secret` 으로 `argocd.argoproj.io/secret-type: repository`
   라벨을 붙여 직접 만든다). **write 키를 쓰지 않는다** — ArgoCD 는 이 레포를
   읽기만 해야 한다(레포 루트 README "왜 앱 소스와 분리하나" 참고). 이 키는
   레포에 커밋하지 않는다.

ECR repository credential(`ecr-mirror-repo`·`ecr-charts-repo`)은 위 GitHub
credential 과 달리 **CronJob 이 자동으로** 만들고 갱신한다 —
`platform/argocd-ecr-credentials/`, `scripts/bootstrap-argocd-ecr-secret.sh`
를 본다. 사람이 손으로 하는 것은 최초 생성(스크립트 실행) 한 번뿐이다.

## Application 목록과 sync-wave

숫자가 작을수록 먼저 적용된다. 같은 wave 안에서는 순서를 보장하지 않으므로,
서로 의존하면 wave 를 나눈다.

| wave | Application | 비고 |
|---|---|---|
| -3 | `gateway-api-crds` | 표준 CRD. 다른 모든 것보다 먼저 |
| -2 | `aws-load-balancer-controller` | vpcId 손으로 채워야 함 |
| -2 | `external-secrets` | serviceAccount 는 eksctl 생성분 재사용 |
| -2 | `metrics-server` | |
| -2 | `karpenter` | serviceAccount role-arn 은 테라폼 output |
| -2 | `argocd-ecr-credentials` | ServiceAccount 는 eksctl 이 실제로 만든다 |
| -1 | `external-secrets-store` | ClusterSecretStore. 컨트롤러가 뜬 다음 |
| -1 | `karpenter-resources` | EC2NodeClass·NodePool. 컨트롤러가 뜬 다음 |
| 0 | `bitcomputer` | 애플리케이션 본체 |
| (없음) | `root` | app-of-apps 자기 자신. wave 애노테이션이 없으면 0 취급이라 상관없다 — 이미 떠 있어야 나머지가 discover 된다 |

## multi-source 와 OCI 인증

`bitcomputer` Application 은 소스가 둘이다 — 차트(OCI, `emr/charts`)와 values
(git, 이 레포의 `envs/prod/values.yaml`). 두 소스를 값 참조로 엮는 문법:

```yaml
sources:
  - repoURL: <ecr>/emr/charts
    chart: bitcomputer
    helm:
      valueFiles:
        - $values/envs/prod/values.yaml   # $values 가 두 번째 source 를 가리킨다
  - repoURL: https://github.com/.../bitcomputer-gitops.git
    ref: values                            # 별칭을 여기서 정의
```

OCI 소스(`emr/mirror`, `emr/charts`)는 **repoURL 에 스킴을 적지 않는다.**
`oci://` 프로토콜 여부는 ArgoCD repository credential secret 의
`enableOCI: "true"` 필드가 정한다 — `platform/argocd-ecr-credentials/` 의
CronJob 이 그 secret 의 password(ECR 토큰)를 6시간마다 갱신한다. 자세한
흐름은 `platform/README.md` 의 "ECR 자격 흐름" 절.

## root 의 self-management

`argocd/root-app.yaml` 의 `source.path` 가 `argocd` 자기 자신이다 — root
Application 은 이 디렉터리 안의 다른 Application 뿐 아니라 **자기 자신의
정의도** git 에서 읽어 반영한다. `bootstrap/root-app.yaml` 은 내용이 같은
사본이다: 최초 1회 손으로 적용하는 부팅용이자, root 가 잘못된 sync 로 죽었을
때 다시 살리는 비상용이다. 평소에 root 를 고칠 때는 `argocd/root-app.yaml`
을 고치고 커밋한다 — `bootstrap/` 쪽은 재해복구 때만 쓴다.
