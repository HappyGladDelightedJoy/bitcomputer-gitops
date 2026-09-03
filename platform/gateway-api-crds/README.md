# gateway-api-crds

`standard-install.yaml` 은 업스트림 Gateway API **v1.2.1 standard channel** 릴리스를
그대로 내려받아 커밋한 것이다. 손대지 않는다.

```bash
curl -sL -o standard-install.yaml \
  https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.2.1/standard-install.yaml
```

## 왜 vendoring 하나

`emr-platform-prod` 클러스터 노드에는 NAT 가 없다. ArgoCD 도 같은 네트워크 안에서
돈다. Kustomize 의 `resources:` 에 `github.com/...` 같은 원격 URL 을 적으면 ArgoCD
`repo-server` 가 sync 때마다 그 URL 을 직접 받아오려 하는데, 이 클러스터에서는 그
요청이 나갈 길이 없다. 그래서 CRD YAML 을 이 레포 안에 파일로 둔다 — ArgoCD 는
git 레포만 읽으면 된다.

## 포함된 CRD (5개, standard channel)

- `gatewayclasses.gateway.networking.k8s.io`
- `gateways.gateway.networking.k8s.io`
- `grpcroutes.gateway.networking.k8s.io`
- `httproutes.gateway.networking.k8s.io`
- `referencegrants.gateway.networking.k8s.io`

experimental channel(TCPRoute 등)은 쓰지 않는다.

## AWS 전용 CRD 와의 관계

`aws-load-balancer-controller` 미러 차트(3.5.0)가 자체 `crds/gateway-crds.yaml` 로
`gateway.k8s.aws` 그룹의 `LoadBalancerConfiguration` · `TargetGroupConfiguration` ·
`ListenerRuleConfiguration` 을 함께 설치한다. 이 셋은 여기 vendoring 한 표준
`gateway.networking.k8s.io` CRD 와 그룹이 달라 충돌하지 않는다 — 서로 보완 관계다.
표준 CRD(Gateway·HTTPRoute 등)가 먼저 있어야 ALB 컨트롤러가 그 리소스를 watch 할
수 있으므로, 이 Application 의 sync-wave 를 aws-load-balancer-controller 보다
앞(-3)에 둔다.

## 버전을 올릴 때

새 버전을 받아 이 파일을 통째로 교체하고, 이 README 상단 버전 표기와 sync 후
`kubectl get crd | grep gateway.networking.k8s.io` 로 실제 적용된 버전을 확인한다.
