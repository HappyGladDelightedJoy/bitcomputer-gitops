# platform/

`argocd/platform-*.yaml` Application 들이 참조하는 원본 매니페스트. Helm 소스인
컴포넌트는 여기에 차트가 없다 — values 만 `argocd/platform-<이름>.yaml` 의
`helm.valuesObject` 에 있다. 예외는 OTel Collector 셋(otel-gateway·otel-node·
otel-cluster)이다 — values 가 길어 `envs/prod/observability/*-values.yaml` 에 두고
multi-source 로 읽는다. 여기 있는 것은 **차트로 표현할 수 없는 raw
매니페스트**(CRD, ClusterSecretStore, EC2NodeClass/NodePool)뿐이다.

```
gateway-api-crds/        Gateway API 표준 CRD v1.2.1 (vendored)
external-secrets/        ClusterSecretStore aws-secrets-manager
karpenter/resources/     EC2NodeClass default · NodePool general · NodePool ai
observability/           Namespace · ExternalSecret(datadog-api-key · otel-db-reader) · ConfigMap otel-db · ConfigMap rds-ca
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
| observability-resources | 이 레포 (raw) | 관측 namespace·시크릿·DB 호스트·RDS CA |
| otel-gateway | 미러 차트 0.173.1(app 0.160.0) · 이미지 contrib 0.160.0 | Datadog AP1 로 내보내는 유일한 출구(PrivateLink) |
| otel-node | 같음 | 노드별 OTLP hostPort·kubelet·파드 로그 |
| otel-cluster | 같음 | k8s_cluster·k8s_objects·prometheus·sql_query |

observability-resources·otel-gateway·otel-node·otel-cluster 넷 모두 `argocd/` 활성 경로에 있다.
실제 수신 확인과 로그 제한·롤백은 `docs/observability-activation.md`를 따른다.

## 사람이 채워야 하는 값

sync 전에(또는 sync 후 Application 의 diff 를 보고) 아래를 실제 값으로 바꾼다.

| 파일 | 필드 | 값 |
|---|---|---|
| `argocd/platform-aws-load-balancer-controller.yaml` | `helm.valuesObject.vpcId` | 테라폼 `environments/prod` output `vpc_id` |
| `argocd/*.yaml` (git 소스 전부) | `repoURL` 의 `REPLACE-connection-id` | 테라폼 output `argocd_gitops_repo_url` 을 통째로 |
| `bootstrap/cluster-in-cluster.yaml` · `appproject-default.yaml` | 클러스터 ARN | 테라폼 output `argocd_cluster_arn` (계약상 이름이 고정이라 이미 채워져 있다) |
| Secrets Manager `emr-platform/prod/datadog` | `api_key` | Datadog AP1 API 키 |
| Secrets Manager `emr-platform/prod/observability-db` | `username`·`password` | emr `scripts/observability/create-reader.sql` 의 `otel_job_reader` 와 64자 16진수 비밀번호 |

ConfigMap `otel-db` 의 `OTEL_DB_HOST` 는 infra `gitops_values.py` 가 맞춘다.

`karpenter` Application 의 `serviceAccount.annotations.eks.amazonaws.com/role-arn`
은 테라폼 `modules/45-karpenter` output(`karpenter_controller_role_arn`)이
설계 계약대로 `arn:aws:iam::642323425230:role/emr-platform-prod-karpenter-controller`
로 고정 이름이라 이미 채워져 있다 — 이름이 바뀌면 여기도 같이 바꾼다.

## 미러 갱신

레포 루트 README "미러 이미지 갱신" 절. 버전은 `scripts/mirror-images.sh` 상단
변수가 진실이고 `scripts/check-mirror-versions.sh` 가 이 디렉터리의 Application 과
대조한다(OTel 이미지 태그는 `envs/prod/observability/*-values.yaml`).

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
python -m unittest discover -s tests -v                                                # upstream 차트를 ghcr.io 에서 받는다
OTELCOL_VALIDATE=1 python -m unittest discover -s tests -p test_observability.py -v    # docker 로 contrib 이미지 validate
```

`-ignore-missing-schemas` 가 CRD 기반 kind(EC2NodeClass·NodePool·
ClusterSecretStore)를 건너뛴다 — 이 클러스터에 실제로 CRD 가 설치된 뒤에야
스키마를 알 수 있기 때문이다. core/built-in kind 는 실제로 검증된다.
