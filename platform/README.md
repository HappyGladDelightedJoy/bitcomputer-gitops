# platform/

`argocd/platform-*.yaml` Application 들이 참조하는 원본 매니페스트. Helm 소스인
컴포넌트는 여기에 차트가 없다 — values 만 `argocd/platform-<이름>.yaml` 의
`helm.valuesObject` 에 있다. 여기 있는 것은 **차트로 표현할 수 없는 raw
매니페스트**(CRD, ClusterSecretStore, EC2NodeClass/NodePool, ECR 자격 CronJob)
뿐이다.

```
gateway-api-crds/        Gateway API 표준 CRD v1.2.1 (vendored)
external-secrets/        ClusterSecretStore aws-secrets-manager
karpenter/resources/     EC2NodeClass default · NodePool general · NodePool ai
argocd-ecr-credentials/  ServiceAccount · Role/RoleBinding · CronJob
```

## 컴포넌트별 요약

| 컴포넌트 | 소스 | 무엇을 하나 |
|---|---|---|
| gateway-api-crds | 이 레포 (raw) | Gateway·HTTPRoute 등 표준 CRD 5개 |
| aws-load-balancer-controller | 미러 차트 3.5.0(=app v3.5.0) | ALB/NLB 를 Gateway API 로 만든다 |
| external-secrets | 미러 차트 2.10.0 | Secrets Manager → K8s Secret |
| external-secrets-store | 이 레포 (raw) | 위 컨트롤러가 쓸 ClusterSecretStore |
| metrics-server | 미러 차트 3.14.0(=app v0.9.0) | HPA 가 보는 CPU 사용량 |
| karpenter | 미러 차트 1.14.1 | general·ai NodePool 을 보고 노드를 만든다 |
| karpenter-resources | 이 레포 (raw) | EC2NodeClass·NodePool 정의 |
| argocd-ecr-credentials | 이 레포 (raw) | ECR 토큰을 6시간마다 repo secret 에 갱신 |

## 사람이 채워야 하는 값

sync 전에(또는 sync 후 Application 의 diff 를 보고) 아래를 실제 값으로 바꾼다.

| 파일 | 필드 | 값 |
|---|---|---|
| `argocd/platform-aws-load-balancer-controller.yaml` | `helm.valuesObject.vpcId` | 테라폼 `environments/prod` output `vpc_id` |
| `argocd-ecr-credentials/serviceaccount.yaml` | `annotations["eks.amazonaws.com/role-arn"]` | `eksctl get iamserviceaccount` 로 확인한 실제 role ARN |
| `argocd-ecr-credentials/cronjob.yaml` | `image` 태그 | `scripts/mirror-images.sh` 가 실제로 민 aws-cli 날짜 태그 |

`karpenter` Application 의 `serviceAccount.annotations.eks.amazonaws.com/role-arn`
은 테라폼 `modules/45-karpenter` output(`karpenter_controller_role_arn`)이
설계 계약대로 `arn:aws:iam::987622176301:role/emr-platform-prod-karpenter-controller`
로 고정 이름이라 이미 채워져 있다 — 이름이 바뀌면 여기도 같이 바꾼다.

## ECR 자격 흐름 (argocd-ecr-credentials)

```
scripts/bootstrap-argocd-ecr-secret.sh   최초 1회, bastion 에서 손으로
   ↓ (kubectl create secret ecr-mirror-repo · ecr-charts-repo)
argocd-ecr-credentials CronJob            6시간마다
   ↓ (aws ecr get-login-password → K8s API PATCH)
두 secret 의 password 필드만 갱신
   ↓
ArgoCD repo-server 가 OCI 소스(emr/mirror, emr/charts) sync 할 때 그 secret 을 씀
```

ECR 인증 토큰은 12시간 만료다. 6시간 주기로 두면 만료 전에 항상 최소 한 번은
갱신되어, 갱신 실패가 한 번 있어도 다음 창에서 복구할 여유가 있다.

## 검증

```bash
python -c "import yaml,glob; [list(yaml.safe_load_all(open(f))) for f in glob.glob('**/*.yaml', recursive=True)]"
MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD:/w" ghcr.io/yannh/kubeconform:latest \
  -strict -ignore-missing-schemas -summary -kubernetes-version 1.34.0 /w/platform/**/*.yaml
bash -n scripts/*.sh
```

`-ignore-missing-schemas` 가 CRD 기반 kind(EC2NodeClass·NodePool·
ClusterSecretStore)를 건너뛴다 — 이 클러스터에 실제로 CRD 가 설치된 뒤에야
스키마를 알 수 있기 때문이다. ServiceAccount·Role·RoleBinding·CronJob 같은
core/built-in kind 는 실제로 검증된다.
