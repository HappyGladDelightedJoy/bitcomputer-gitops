# Host Map 객체 수집 검증과 활성화

이 구성은 기존 OTel 수집을 교체하지 않고 Host Map에 필요한 Kubernetes 객체 정보를 시험하는 추가 경로다. 두 Application은 `argocd/staged/`에 있고 자동 Sync도 꺼져 있다. **PR 병합만으로 Collector가 배포되거나 Host Map이 완성되지 않는다.**

## 변경 범위

```text
기존 node / cluster Collector → 기존 gateway → 기존 API·Trace·Logs endpoint

Kubernetes API (get/list/watch)
 → otel-orchestrator-cluster (stock Contrib 0.160.0)
 → otel-orchestrator-gateway (객체 전용 수정 distribution)
 → orchestrator.ap1.datadoghq.com PrivateLink
 → Kubernetes Explorer / Host Map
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

## 실제 시험 준비 — PR 검증과 별도 단계

기존 수집 설정을 변경하기 전에 다음 추가 경로만 활성화해 화면을 확인할 수 있다. 현재는 활성화하지 않은 상태다.

1. 대상 계정 `987622176301`, 클러스터 `emr-platform-prod`인지 확인한다. infra plan은 기존 리소스 교체 없이 orchestrator endpoint 1개만 추가해야 한다.
2. endpoint가 Available이고 Private DNS가 `orchestrator.ap1.datadoghq.com`에 연결됐는지 확인한다. B subnet Pod는 VPC 내부로 A/C endpoint를 사용한다. TLS hostname 검증을 끄지 않는다.
3. `orchestrator` workflow를 **main에서 수동 실행**한다. 최초에는 publish=false로 검사하고, 게시할 때 publish=true를 선택한다. 빌드/검증된 artifact만 기존 `AWS_MIRROR_ROLE_ARN`으로 ECR에 게시한다. 동일 태그가 있으면 config digest를 비교해 일치할 때만 재사용하며 불일치하면 덮어쓰지 않고 실패한다. 소스/도구 변경으로 artifact가 달라지면 VERSION과 gateway image tag를 함께 올린다.
4. 노드별 CPU/메모리 requests 여유와 Pod IP 여유를 확인한다. 새 Pod 때문에 기존 앱이 Pending이 되거나 불필요한 scale-out이 발생하지 않도록 시험 전에 확인한다.
5. 기존 대시보드/모니터 설정과 최근 수집 상태를 저장한다. 앱 요청 수·오류율·지연, 로그/Trace 최근 시각, 기존 Collector 큐/전송 실패, 기존 Pod/Node 수를 기록한다. 트래픽이 다른 구간의 단순 총합을 일치 기준으로 삼지 않는다.
6. 기존 ESO Secret의 존재만 확인한다. 키 값을 출력하지 않는다.

```bash
kubectl -n observability get secret datadog-api-key
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl -n argocd get applications
```

## 시험 경로 활성화 순서

이미지와 endpoint 준비 후 gateway → cluster 순서다. 현재 staged Application의 values ref는 main이다. PR을 merge하기 전에 시험하려면 복사한 Application의 **values source targetRevision만 검토한 PR head SHA로 고정**한 후 적용한다. 이를 main으로 착각해 시험하지 않는다. 기존 Application은 수정하지 않는다.

```bash
kubectl apply -f argocd/staged/platform-otel-orchestrator-gateway.yaml
# Argo CD에서 otel-orchestrator-gateway를 수동 Sync, Ready 확인
kubectl -n observability rollout status deployment/otel-orchestrator-gateway
kubectl apply -f argocd/staged/platform-otel-orchestrator-cluster.yaml
# Argo CD에서 otel-orchestrator-cluster를 수동 Sync, Ready 확인
kubectl -n observability rollout status deployment/otel-orchestrator-cluster
```

apply는 Application 생성이며 autosync가 없으므로 이것만으로 Pod가 뜨지 않는다. main OIDC 역할로 PR branch에서 이미지를 게시할 수 없다. merge 전 시험에 필요한 이미지 준비는 검증 artifact와 별도의 승인된 게시 경로가 필요하다. PR CI는 이미지 게시나 위 명령을 실행하지 않는다.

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

## 시험 중단·정리

문제가 생기면 객체 수집기부터 중단하고 gateway 큐가 비워지는지 확인한다. autosync가 없으므로 두 신규 Deployment만 중단할 수 있다. 기존 otel-cluster/node/gateway는 건드리지 않는다.

```bash
kubectl -n observability scale deployment/otel-orchestrator-cluster --replicas=0
# gateway 자체 지표의 exporter queue_size=0 및 전송 오류 해소 확인 후
kubectl -n observability scale deployment/otel-orchestrator-gateway --replicas=0
# 완전히 정리할 때에는 아래 두 신규 Application만 삭제
kubectl -n argocd delete application otel-orchestrator-cluster otel-orchestrator-gateway
```

finalizer가 신규 자원만 정리한다. queue가 남은 채 gateway Pod를 삭제하면 emptyDir 데이터도 사라진다. Datadog에 이미 수신된 객체/태그는 즉시 삭제되는 것이 아니므로 종료된 객체가 사라지는 시점도 확인한다. AWS endpoint 삭제는 별도 Terraform plan으로 판단하며 기존 endpoint·ESO Secret을 삭제하지 않는다.

## 근거

- [Datadog Kubernetes Explorer의 OTel 수집](https://docs.datadoghq.com/containers/monitoring/kubernetes_explorer/)
- [Datadog Host Map의 Host/Pod 계층](https://docs.datadoghq.com/infrastructure/hostmap/)
- [Datadog Host Map widget의 지표 연결](https://docs.datadoghq.com/dashboards/widgets/hostmap/)
