# argocd/

app-of-apps 의 몸통. Argo CD 가 `root` Application 을 통해 이 디렉터리 **바로 아래
파일**을 스스로 발견해 관리한다(자기 자신 포함). 하위 디렉터리는 읽지 않으므로
(`recurse` 기본값 false) `argocd/staged/` 는 배포되지 않는다 — 아래 "argocd/staged/" 절.
Argo CD 자체는 **EKS Capability(AWS 관리형)** 라 이 레포가 설치하지 않는다 — infra 레포
`eksctl/argocd-capability.yaml`.

## 왜 관리형인가

자체 호스팅 ArgoCD 는 클러스터 안에서 이 레포(GitHub)를 읽어야 한다. 이 VPC 엔
NAT 도 GitHub 엔드포인트도 없다 — PoC 가 ArgoCD 없이 `kubectl apply` 로 검증돼
드러나지 않았던 구멍이다. 관리형은 AWS 컨트롤 플레인에서 돌며 GitHub 는
CodeConnections, ECR 은 Capability Role IAM 으로 읽고, private 엔드포인트만
있는 클러스터에 access entry 로 들어온다. 그래서 ArgoCD 이미지 미러·ECR 토큰
갱신 CronJob·deploy key 가 전부 사라졌다(2026-09-04).

## 관리형 제약이 이 디렉터리에 남긴 것

| 항목 | 값 | 이유 |
|---|---|---|
| git `repoURL` | `https://codeconnections.ap-northeast-2.amazonaws.com/git-http/<계정>/<리전>/<connection-id>/HappyGladDelightedJoy/bitcomputer-gitops.git` | GitHub 직접 URL 이 아니다. 테라폼 output `argocd_gitops_repo_url` 을 그대로 복사한다. `REPLACE-connection-id` 가 자리표시자 |
| ECR `repoURL` | `<계정>.dkr.ecr.ap-northeast-2.amazonaws.com/emr/mirror` + `chart:` | 스킴 없음(Helm 형식). Capability Role 의 ECR pull 권한으로 읽는다 |
| `destination` | `name: in-cluster` | `https://kubernetes.default.svc` 는 지원하지 않는다. `bootstrap/cluster-in-cluster.yaml` 이 클러스터 ARN 을 이 이름으로 등록한다 |
| 네임스페이스 | 전부 `argocd` | capability 를 만들 때 정한 네임스페이스에만 Application·AppProject 를 둘 수 있다 |
| AppProject | `bootstrap/appproject-default.yaml` 에 `sourceNamespaces: [argocd]` | 관리형이 요구한다 |

## 손으로 하는 것 (bootstrap)

이 레포가 관리하지 않는, 그래서 사람이 순서대로 해야 하는 것:

1. **CodeConnections 승인.** 테라폼이 만든 connection 을 콘솔(Developer Tools →
   Connections)에서 GitHub 에 연결한다. 한 번. AVAILABLE 이 될 때까지 Argo CD 는
   이 레포를 읽지 못한다.
2. **Identity Center.** 관리형 Argo CD 의 유일한 로그인 수단. 인스턴스와 사용자가
   있어야 capability 를 만들 수 있다.
3. **capability 생성.** infra 레포에서 `eksctl create capability -f eksctl/argocd-capability.yaml`.
   그 뒤 infra `enable_argocd_cluster_access=true` apply — 이걸 빼면 capability 는
   ACTIVE 인데 배포 권한이 0 이다.
4. **이 레포에서 셋 순서대로 apply:**

```bash
kubectl apply -f bootstrap/cluster-in-cluster.yaml     # 클러스터 ARN 을 in-cluster 로 등록
kubectl apply -f bootstrap/appproject-default.yaml     # sourceNamespaces
kubectl apply -f bootstrap/root-app.yaml               # app-of-apps
```

write 권한은 어디에도 없다 — Capability Role 은 `codeconnections:UseConnection`
과 ECR pull 뿐이다(레포 루트 README "왜 앱 소스와 분리하나" 참고).

## Application 목록과 sync-wave

숫자가 작을수록 먼저 적용된다. 같은 wave 안에서는 순서를 보장하지 않으므로,
서로 의존하면 wave 를 나눈다.

| wave | Application | 비고 |
|---|---|---|
| -3 | `gateway-api-crds` | 표준 CRD. 다른 모든 것보다 먼저 |
| -2 | `aws-load-balancer-controller` | vpcId 손으로 채워야 함 |
| -2 | `external-secrets` | serviceAccount 는 eksctl 생성분 재사용 |
| -2 | `karpenter` | serviceAccount role-arn 은 테라폼 output |
| -1 | `external-secrets-store` | ClusterSecretStore. 컨트롤러가 뜬 다음 |
| -1 | `karpenter-resources` | EC2NodeClass·NodePool. 컨트롤러가 뜬 다음 |
| 0 | `bitcomputer` | 애플리케이션 본체 |
| (없음) | `root` | app-of-apps 자기 자신. wave 애노테이션이 없으면 0 취급이라 상관없다 — 이미 떠 있어야 나머지가 discover 된다 |
| 1 | `observability-resources` | 활성 경로. 관측 namespace·시크릿·DB 연결 설정 |
| 2 | `otel-gateway` | 활성 경로. PrivateLink를 통한 Datadog 전송 |
| 2 | `otel-orchestrator-gateway` | 활성 경로. 객체 전용 PrivateLink 전송·자동 Sync |
| 3 | `otel-node` | 활성 경로. 노드별 OTLP 수신·kubelet·보호된 앱 로그 |
| 3 | `otel-cluster` | 활성 경로. 클러스터 상태·이벤트·작업 DB 지표 |
| 3 | `otel-orchestrator-cluster` | 활성 경로. Kubernetes 객체 watch/snapshot·자동 Sync |

## argocd/staged/

**root 는 이 디렉터리의 하위 디렉터리를 읽지 않는다.** `root-app.yaml` 에 directory
설정이 없어 `recurse` 가 기본값 false 라, `argocd/` 바로 아래 파일만 Application 으로
만든다. 그래서 전제가 갖춰지기 전의 Application 을 `argocd/staged/` 에 두고 main 에
병합해도 배포되지 않는다.

켜는 것은 `git mv argocd/staged/platform-<x>.yaml argocd/` 커밋 하나다(끄는 것은 그 반대).
**root 에 `directory.recurse: true` 를 켜면 staged 에 있는 것까지 한꺼번에 배포된다.**
관측 스택의 확인·롤백 순서는 `docs/observability-activation.md`.
Application의 wave만으로 자식 파드의 Ready까지 보장되지는 않으므로 별도 확인한다.

## multi-source

`bitcomputer` Application 은 소스가 둘이다 — 차트(ECR, `emr/charts`)와 values
(git, 이 레포의 `envs/prod/values.yaml`). 두 소스를 값 참조로 엮는 문법:

```yaml
sources:
  - repoURL: <ecr>/emr/charts
    chart: bitcomputer
    helm:
      valueFiles:
        - $values/envs/prod/values.yaml   # $values 가 두 번째 source 를 가리킨다
  - repoURL: https://codeconnections.../bitcomputer-gitops.git
    ref: values                            # 별칭을 여기서 정의
```

AWS 는 Application 이 upstream 과 동일하게 동작한다고 하지만, CodeConnections
소스를 `ref` 로 쓰는 multi-source 는 **실측 전**이다. 안 되면 values 를 차트에
넣고 이미지 태그를 `helm.parameters` 로 넘기는 우회가 있다.

## root 의 self-management

`argocd/root-app.yaml` 의 `source.path` 가 `argocd` 자기 자신이다 — root
Application 은 이 디렉터리 안의 다른 Application 뿐 아니라 **자기 자신의
정의도** git 에서 읽어 반영한다. `bootstrap/root-app.yaml` 은 내용이 같은
사본이다: 최초 1회 손으로 적용하는 부팅용이자, root 가 잘못된 sync 로 죽었을
때 다시 살리는 비상용이다. 평소에 root 를 고칠 때는 `argocd/root-app.yaml`
을 고치고 커밋한다 — `bootstrap/` 쪽은 재해복구 때만 쓴다.

## 확인 필요 (관리형 제약)

- **sync timeout 120초 고정.** `seed-data` Job 은 PostSync 훅이고 4.5분 걸린다.
  훅 완료를 기다리다 타임아웃이면 sync 가 Failed 로 남을 수 있다(Job 은 계속
  돈다). 실측해서 안 되면 적재 Job 을 훅이 아니라 이름에 sha 를 넣은 일반 Job
  으로 바꾼다.
- Notifications 컨트롤러·CMP 없음. 둘 다 안 쓴다.
- app-of-apps 에서 wave 가 자식 헬스를 기다리는지는 관리형의 Application 헬스 설정에 달렸고, 기다리지 않으면 wave 는 생성 순서일 뿐이다.
