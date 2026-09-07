# platform/

`argocd/platform-*.yaml` Application 들이 참조하는 원본 매니페스트. Helm 소스인
컴포넌트는 여기에 차트가 없다 — values 만 `argocd/platform-<이름>.yaml` 의
`helm.valuesObject` 에 있다. 여기 있는 것은 **차트로 표현할 수 없는 raw
매니페스트**(CRD, ClusterSecretStore, EC2NodeClass/NodePool)뿐이다.

```
gateway-api-crds/        Gateway API 표준 CRD v1.2.1 (vendored)
external-secrets/        ClusterSecretStore aws-secrets-manager
karpenter/resources/     EC2NodeClass default · NodePool general · NodePool ai
```

## 컴포넌트별 요약

| 컴포넌트 | 소스 | 무엇을 하나 |
|---|---|---|
| gateway-api-crds | 이 레포 (raw) | Gateway·HTTPRoute 등 표준 CRD 5개 |
| aws-load-balancer-controller | 미러 차트 3.5.0(=app v3.5.0) | ALB/NLB 를 Gateway API 로 만든다 |
| external-secrets | 미러 차트 2.10.0 | Secrets Manager → K8s Secret |
| external-secrets-store | 이 레포 (raw) | 위 컨트롤러가 쓸 ClusterSecretStore |
| (metrics-server) | EKS 관리형 애드온. eksctl 이 기본 설치 | HPA 가 보는 CPU 사용량. 이 레포가 관리하지 않는다 |
| karpenter | 미러 차트 1.14.1 | general·ai NodePool 을 보고 노드를 만든다 |
| karpenter-resources | 이 레포 (raw) | EC2NodeClass·NodePool 정의 |

## 사람이 채워야 하는 값

sync 전에(또는 sync 후 Application 의 diff 를 보고) 아래를 실제 값으로 바꾼다.

| 파일 | 필드 | 값 |
|---|---|---|
| `argocd/platform-aws-load-balancer-controller.yaml` | `helm.valuesObject.vpcId` | 테라폼 `environments/prod` output `vpc_id` |
| `argocd/*.yaml` (git 소스 전부) | `repoURL` 의 `REPLACE-connection-id` | 테라폼 output `argocd_gitops_repo_url` 을 통째로 |
| `bootstrap/cluster-in-cluster.yaml` · `appproject-default.yaml` | 클러스터 ARN | 테라폼 output `argocd_cluster_arn` (계약상 이름이 고정이라 이미 채워져 있다) |

`karpenter` Application 의 `serviceAccount.annotations.eks.amazonaws.com/role-arn`
은 테라폼 `modules/45-karpenter` output(`karpenter_controller_role_arn`)이
설계 계약대로 `arn:aws:iam::987622176301:role/emr-platform-prod-karpenter-controller`
로 고정 이름이라 이미 채워져 있다 — 이름이 바뀌면 여기도 같이 바꾼다.

## 미러 갱신

레포 루트 README "미러 이미지 갱신" 절. 버전은 `scripts/mirror-images.sh` 상단
변수가 진실이고 `scripts/check-mirror-versions.sh` 가 이 디렉터리의 Application 과
대조한다.

## ECR 접근

관리형 Argo CD 가 `emr/mirror` `emr/charts` 를 읽는 인증은 Capability Role 의
`AmazonEC2ContainerRegistryPullOnly` 다(infra `modules/47-argocd`). repository
secret 도 토큰 갱신도 없다. 이전 설계의 `argocd-ecr-credentials` CronJob 은
2026-09-04 에 지웠다.

## 검증

```bash
python -c "import yaml,glob; [list(yaml.safe_load_all(open(f))) for f in glob.glob('**/*.yaml', recursive=True)]"
MSYS_NO_PATHCONV=1 docker run --rm -v "$PWD:/w" ghcr.io/yannh/kubeconform:latest \
  -strict -ignore-missing-schemas -summary -kubernetes-version 1.34.0 /w/platform/**/*.yaml
bash -n scripts/*.sh
```

`-ignore-missing-schemas` 가 CRD 기반 kind(EC2NodeClass·NodePool·
ClusterSecretStore)를 건너뛴다 — 이 클러스터에 실제로 CRD 가 설치된 뒤에야
스키마를 알 수 있기 때문이다. core/built-in kind 는 실제로 검증된다.
