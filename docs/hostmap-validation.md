# Kubernetes 객체 수집 자동 배포와 Host Map 검증

이 구성은 기존 OTel 수집을 유지하면서 Kubernetes 객체 정보를 추가 전송한다. 두 Application은 `argocd/` 최상위에 있으며 자동 Sync·selfHeal·prune을 사용한다. **main에 반영되면 기존 root가 두 Application을 자동 관리하고, 다음 재구축에서도 root bootstrap 이후 별도 수동 적용·Sync 없이 배포한다.** root의 재귀 탐색은 켜지 않으므로 다른 staged Application은 활성화되지 않는다.

자동 배포는 수집기 누락을 방지하는 변경이다. Kubernetes Explorer의 객체 수신과 native Host Map의 Pod·CPU 연결은 별도 검증 대상이며, 자동 배포만으로 Host Map 완성을 보장하지 않는다. 기존 수동 Application과 이름·namespace·Helm releaseName이 같으므로 별도 복제본을 만들지 않는다. Collector values의 설정·이미지·RBAC·자원 요청은 그대로 유지한다.

## 변경 범위

```text
기존 node / cluster Collector → 기존 gateway → 기존 API·Trace·Logs endpoint

Kubernetes API (get/list/watch)
 → otel-orchestrator-cluster (stock Contrib 0.160.0)
 → otel-orchestrator-gateway (객체 전용 수정 distribution)
 → orchestrator.ap1.datadoghq.com PrivateLink
 → Kubernetes Explorer 객체 표시 → Host Map 연결은 아래 기준으로 별도 검증
```

기존 세 Collector의 values, 활성 Application, 앱 계측, Firehose/Metric Streams, 기존 대시보드/알림을 바꾸지 않는다. 새 객체 Collector는 앱 메트릭·로그·트레이스, DB query, Kubernetes 이벤트를 수집하지 않는다. 기존 Event·Argo·Gateway 로그는 원래 경로에서 계속 수집한다.

별도 리소스 이름과 Service를 사용해 중복 배포/기존 Service selector 연결을 피한다. 다만 새 Pod도 CPU·메모리·IP를 사용하며, 기존 노드 수집기는 새 Pod의 실제 자원 사용량과 로그를 관측한다. 기존 `otel-collector` Prometheus scrape는 새 Collector 자체 지표도 발견하므로 전체 Collector 수·큐 지표 합계는 달라질 수 있다. 이는 앱 요청의 중복 전송과 구분해 해석한다.

| 추가 항목 | 범위 |
|---|---|
| AWS | infra PR의 객체 endpoint 1개. 서울 A/C ENI 각 1개. 기존 SG 재사용 |
| Kubernetes | Deployment 2개/Pod 총 2개, ConfigMap·ServiceAccount 각 2개, gateway Service, cluster 읽기 전용 ClusterRole/Binding |
| Pod 자원 요청 | 총 CPU 200m, 메모리 512Mi. 실제 사용량과 노드 여유는 별도 검사 |
| 이미지 | 기존 ECR repository에 수정 이미지 태그 `0.160.0-hostmap.1` 추가. 원본 `0.160.0`은 유지 |
| Helm | 기존 미러 chart `0.173.1` 재사용. 새 chart/ECR repository 불필요 |
| 시크릿 | 기존 ESO가 생성한 `observability/datadog-api-key`의 DD_API_KEY를 gateway만 참조. DB 시크릿은 참조하지 않음 |

수정 이미지는 upstream 파일을 그대로 복사한 미러가 아니다. `collectors/orchestrator/`에 source 고정, 수정 경계, 빌드와 테스트가 함께 있다. 다른 Collector 이미지로 사용하지 않는다.

## 객체 정보와 전송 보완

Pod, Node, Namespace, Deployment, ReplicaSet, DaemonSet, StatefulSet, HPA를 watch하고 3분마다 snapshot을 읽는다. 실제 `k8s.cluster.uid`를 Kubernetes API에서 탐지한다. Collector 자신의 Node를 모든 객체에 공통으로 붙이지 않는다.

수정 gateway는 타입별 필드 허용 목록으로 객체를 최소화한다. UID/이름/namespace/resourceVersion, ownerReferences, Node 연결, 주요 상태·자원·이미지 정보는 보존하며 env/args/command, annotations, 자유 형식 메시지와 임의 attributes 등은 보내지 않는다. Pod template, init/ephemeral container도 처리한다. 지원하지 않는 객체와 잘못된 데이터는 원문 전송하지 않는다. 따라서 Explorer 원본 YAML에는 의도적으로 생략되는 필드가 있다. 상세 스케줄링 사유는 기존 Kubernetes 이벤트·로그와 함께 조사한다.

원본 exporter는 객체 전송 오류를 기록하고 성공을 반환했다. 수정본은 전송 실패를 retry 계층에 전달하고, 실패 전에 채운 cache 때문에 재시도 batch가 빈 것으로 처리되지 않게 한다. 객체 경로는 at-least-once다. 일부 chunk가 성공한 뒤 다른 chunk가 실패하면 성공한 chunk도 다시 전송될 수 있다. Datadog 최종 집계에서 UID/resourceVersion으로 같은 객체가 중복 표시되지 않는지는 실제 검증 항목이다.

gateway는 file_storage 큐를 사용한다. 컨테이너 프로세스 재시작에서는 복구하지만, **emptyDir이므로 Pod 교체·삭제/노드 장애에서는 큐를 보존하지 않는다.** cluster의 메모리 queue·batch도 프로세스 교체 시 영속 보존되지 않는다. snapshot은 이후의 현재 상태를 복구하며 순간적인 모든 watch 이벤트를 복원하지 않는다. 장기 영속 이벤트 보장이 필요하면 별도 storage/HA 설계로 확장해야 한다.

## PR에서 수행하는 검증

`chart` workflow는 기존 차트·Collector 회귀 검사와 새 객체 경로의 리소스 이름/권한/연결 계약을 검사한다. `orchestrator` workflow는 이 기능만 별도로 검사한다.

1. 고정 source의 실제 exporter 테스트: 민감정보 제거, watch/pull, 중첩 template, cluster/Node 연결, 실패 반환, retry cache, 잘못된 입력 처리.
2. 최소 Collector Linux 바이너리 및 컨테이너 이미지 빌드.
3. 이미지의 수정 가능한 HIGH/CRITICAL 취약점 검사.
4. Helm으로 렌더된 실제 설정을 두 Linux 이미지의 `validate`에 입력. network none과 가짜 service account로 AWS·Kubernetes에 접속하지 않음.
5. 합성 OTLP → 실제 gateway 바이너리 → localhost intake: 503 후 **자동 재시도**, wire payload 해독, 다른 telemetry 차단, 재시작 후 큐 복구.

로컬 재현:

```bash
bash collectors/orchestrator/build.sh test
bash collectors/orchestrator/build.sh build
docker build -t emr-orchestrator:test collectors/orchestrator
python3 -m pip install PyYAML==6.0.2 zstandard==0.25.0
helm pull oci://ghcr.io/open-telemetry/opentelemetry-helm-charts/opentelemetry-collector --version 0.173.1
export OTEL_COLLECTOR_CHART="$PWD/opentelemetry-collector-0.173.1.tgz"
python3 -m unittest discover -s tests -v
python3 scripts/validate-orchestrator.py --chart "$OTEL_COLLECTOR_CHART" --gateway-image emr-orchestrator:test
python3 tests/runtime_orchestrator.py --binary collectors/orchestrator/.build/dist/otelcol-orchestrator
```

Linux Docker 검증을 생략했다면 그 검사를 통과했다고 기록하지 않는다. 이 시험은 Datadog backend의 Host Map 표시 성공을 증명하지 않는다.

## 재구축 전 준비 — 자동 배포의 선행 조건

다음 항목을 root bootstrap 전에 준비한다. Application 자동 Sync가 AWS endpoint 생성, ECR 이미지 게시, API key 발급을 대신하지는 않는다. 재구축 시 이미 남아 있는 이미지·시크릿은 재사용한다.

1. 대상 계정 `987622176301`, 클러스터 `emr-platform-prod`인지 확인한다. infra에서 orchestrator endpoint가 활성화되어 있는지 plan으로 확인한다. 이 GitOps 자동 배포 변경 자체는 AWS 리소스를 추가하거나 교체하지 않는다.
2. endpoint가 Available이고 Private DNS가 `orchestrator.ap1.datadoghq.com`에 연결됐는지 확인한다. B subnet Pod는 VPC 내부로 A/C endpoint를 사용한다. TLS hostname 검증을 끄지 않는다.
3. ECR에 기존 Helm chart `0.173.1`, Contrib 이미지 `0.160.0`, 객체 gateway 이미지 `0.160.0-hostmap.1`이 있는지 확인한다. 객체 이미지가 없거나 소스를 변경했을 때만 `orchestrator` workflow를 **main에서 수동 실행**한다. 최초에는 publish=false로 검사하고, 게시할 때 publish=true를 선택한다. 빌드/검증된 artifact만 기존 `AWS_MIRROR_ROLE_ARN`으로 ECR에 게시한다. 동일 태그가 있으면 config digest를 비교해 일치할 때만 재사용하며 불일치하면 덮어쓰지 않고 실패한다. 소스/도구 변경으로 artifact가 달라지면 VERSION과 gateway image tag를 함께 올린다.
4. 노드별 CPU/메모리 requests 여유와 Pod IP 여유를 확인한다. 새 Pod 때문에 기존 앱이 Pending이 되거나 불필요한 scale-out이 발생하지 않도록 시험 전에 확인한다.
5. 기존 대시보드/모니터 설정과 최근 수집 상태를 저장한다. 앱 요청 수·오류율·지연, 로그/Trace 최근 시각, 기존 Collector 큐/전송 실패, 기존 Pod/Node 수를 기록한다. 트래픽이 다른 구간의 단순 총합을 일치 기준으로 삼지 않는다.
6. 기존 ESO Secret의 존재만 확인한다. 키 값을 출력하지 않는다.

```bash
kubectl -n observability get secret datadog-api-key
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl -n argocd get applications
```

## 자동 배포와 재구축 후 확인

기존 bootstrap 절차로 root Application을 적용한다. root가 `argocd/`에서 두 Application을 발견하고, 각 Application의 자동 Sync가 Collector를 배포한다. 이미 root가 실행 중이라면 변경이 main에 반영된 뒤 root의 자동 동기화로 적용된다.

```bash
# 최초 재구축 때만, 기존 cluster-in-cluster/AppProject 준비 후 실행
kubectl apply -f bootstrap/root-app.yaml
# Application과 Deployment 생성 여부부터 확인한다. 없으면 root의 Sync 오류를 조사한다.
kubectl -n argocd get applications otel-orchestrator-gateway otel-orchestrator-cluster
kubectl -n observability get deployments otel-orchestrator-gateway otel-orchestrator-cluster
kubectl -n observability rollout status deployment/otel-orchestrator-gateway --timeout=5m
kubectl -n observability rollout status deployment/otel-orchestrator-cluster --timeout=5m
```

Application 생성 순서는 기존 observability-resources의 wave 1 → gateway의 wave 2 → cluster의 wave 3이다. **Application의 wave는 자식 Pod의 Ready를 기다리는 배포 장벽이 아니다.** gateway나 ESO Secret이 아직 준비되지 않았다면 Pod 상태와 전송 재시도를 함께 확인한다. 기존 cluster→gateway 전송은 `max_elapsed_time: 0s`로 재시도하며, 제한된 큐가 무한한 데이터를 보존하는 것은 아니다.

두 Application의 Synced·Healthy만으로 Datadog 수신을 판단하지 않는다. endpoint DNS/TLS, Collector 전송 실패·큐 적체, Explorer의 최신 객체 UID와 아래 비교 기준까지 확인한다. 기존 수동 배포가 있다면 Application/Deployment UID와 Pod 시작 시각을 전후 비교해 중복 생성·불필요한 재시작 여부도 확인한다.

PR CI는 이미지 게시나 클러스터 배포를 실행하지 않는다. main OIDC 역할로 PR branch에서 이미지를 게시할 수 없다. main 반영 전 시험이 필요하면 검증 대상 SHA와 게시된 이미지를 명시하고 기존 운영 경로와 구분한다.

별도 시험 namespace만 보이는 Map 필터를 사용할 수 있지만, Node는 cluster-scoped이고 실제 cluster UID를 유지한다. 화면 필터를 완전한 데이터 격리로 취급하거나 가짜 UID를 넣어 연결 성공을 가장하지 않는다.

## Host Map 합격 기준

먼저 Kubernetes Explorer에서 실제 Pod/Node 객체가 있는지 확인한 뒤 Host Map에서 Main=Host, Secondary=Pod로 설정한다. 처음에는 CPU가 없는 객체를 숨기지 않는다. 그래야 객체 미수신과 CPU metric 연결 실패를 구분할 수 있다.

| 항목 | 실제 비교 방법 |
|---|---|
| Node와 Pod 소속 | 동일 cluster 범위와 동일 시점의 kubectl 결과를 대조. Pod UID/namespace/nodeName이 일치 |
| 노드별 Pod 개수 | 종료된 Job·Pending·삭제 중 객체의 포함 기준을 맞춰 비교. 단순 전체 행 수와 비교하지 않음 |
| CPU 색상 | UI의 실제 수신 metric을 선택하고 해당 Pod UID/Node와 연결. core 수, 0~1 비율, % 단위를 구분 |
| No Data | 객체 자체 부재 / metric 부재 / 태그 join 실패 / 필터 불일치를 별도로 조사 |
| 중복 host | EC2 instance ID/providerID와 OTel host 이름의 연결을 확인. 객체 추가만으로 중복이 자동 해결됐다고 판단하지 않음 |
| 클릭 상세 | 선택한 Pod/Node의 실제 상세로 이동하고 같은 UID의 상태·로그/지표가 표시 |
| 변경 반영 | 시험 Pod 생성/종료·Ready 변화가 수신 간격과 backend 갱신을 거쳐 반영되는지 시각 기록 |
| 기존 대시보드 | 기존 서비스 이름/metric 태그가 바뀌지 않고 앱 지표 중복 없음. 신규 Pod/Collector 자체 지표로 달라지는 합계는 구분 |

30분 등 여러 snapshot/수집 주기를 포함하는 관찰 구간을 두고 기존 수집 지연·누락·새 알림이 생기는지 확인한다. 무조건 특정 초 안에 Host Map이 갱신된다고 가정하지 말고 관찰한 지연을 기록한다.

## HPA → Karpenter 시연

Host Map 표시 검사에 합격한 뒤 별도 시험 워크로드로 진행한다. HPA desired/current/Ready, Pending Pod, Node Ready 수와 Karpenter 생성 이벤트를 같은 시간대 그래프로 놓는다. CPU 상승 자체가 Karpenter의 직접 트리거는 아니다. 기존 Node에 추가 Pod를 수용할 여유가 있으면 Node가 늘지 않는 것이 정상이다.

합격 기록: 부하 발생 → HPA desired 증가 → Pod 생성/Pending → Karpenter NodeClaim/Node 생성 → Ready/Pod 배치. 실제로 발생하지 않은 단계를 CPU 그래프만 보고 추정하지 않는다. 일시적 Pending은 Map 갱신 사이에서 사라질 수 있어 기존 이벤트 로그도 함께 확인한다.

## 중단·되돌리기

자동 Sync·selfHeal을 켠 뒤에는 `kubectl scale`이나 Application 삭제만으로 지속 중단할 수 없다. 각 Application 또는 root가 Git 상태로 되돌린다. 기존 otel-cluster/node/gateway를 수정하지 않고 다음 순서로 객체 경로만 중단한다.

자동 배포 계약 테스트는 두 수집기의 활성 상태를 요구한다. 아래 중단 변경은 각 단계에서 해당 테스트도 의도한 중단 정책에 맞게 함께 수정·검증하여 반영한다.

1. `argocd/platform-otel-orchestrator-cluster.yaml`을 Git에서 staged로 되돌려 main에 반영한다. root의 prune과 기존 finalizer가 객체 수집기만 정리한 것을 확인한다. 이때 수집기의 메모리 큐·batch에 남은 정보는 소실될 수 있다.
2. gateway의 exporter queue_size=0 및 전송 오류 해소를 확인한다.
3. `argocd/platform-otel-orchestrator-gateway.yaml`도 staged로 되돌려 main에 반영한다. root가 gateway 자원을 정리한 것을 확인한다.
4. staged Application을 수동 시험용으로 보관하려면 `automated`도 제거한다. 다시 자동 배포하려면 두 파일을 최상위로 복귀하고 자동 Sync와 자동 배포 계약 테스트를 복구한다.

finalizer는 해당 객체 수집기 자원만 정리한다. queue가 남은 채 gateway Pod를 삭제하면 emptyDir 데이터도 사라진다. Datadog에 이미 수신된 객체/태그는 즉시 삭제되는 것이 아니므로 종료된 객체가 사라지는 시점도 확인한다. AWS endpoint 삭제는 별도 Terraform plan으로 판단하며 기존 endpoint·ESO Secret을 삭제하지 않는다.

## 근거

- [Datadog Kubernetes Explorer의 OTel 수집](https://docs.datadoghq.com/containers/monitoring/kubernetes_explorer/)
- [Datadog Host Map의 Host/Pod 계층](https://docs.datadoghq.com/infrastructure/hostmap/)
- [Datadog Host Map widget의 지표 연결](https://docs.datadoghq.com/dashboards/widgets/hostmap/)
