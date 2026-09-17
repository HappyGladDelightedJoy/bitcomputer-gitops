# prod OTel 수집 활성화와 확인

## 적용 범위

GitOps #39가 반영한 `sha-d6ba3ad` 앱 이미지에는 Java agent와 Python SDK가 포함돼 있다.
prod의 `observability.enabled: true`는 Spring Boot·llm-gateway·prescription-api·
certificate-api·validation-agent·xraygraph 여섯 Deployment에 계측 환경변수를 주입한다.
frontend·flask-radiology·ArangoDB는 이 스위치로 계측되지 않는다.

`argocd/platform-otel-node.yaml`을 root가 읽는 경로에 두어 노드별 Collector
DaemonSet을 배포한다. 앱 → 노드 hostPort 4317 → 기존 Gateway → Datadog PrivateLink
경로로 전송한다. Node는 kubelet 메트릭과 파드 로그도 수집한다. 클러스터 상태·이벤트·
작업 DB 지표는 이미 활성 경로에 있는 Cluster Collector가 담당한다.
앱 로그는 SDK exporter를 켜지 않고 stdout을 `file_log`로 수집한다.

이미지 태그·차트 버전·AWS 리소스는 변경하지 않는다. 차트 기본값은 false이고 prod만 켠다.
이 설정만으로 Datadog 대시보드·브라우저 RUM이 생성되지는 않는다.

## 원문 로그를 보내지 않는 이유

기존 앱 로그에는 환자 식별자·요청 URI·오류 응답 내용이 포함될 수 있다.
Node의 `transform/emr_logs`가 `bitcomputer` namespace와 namespace를 판별하지 못한
로그에 다음 정책을 적용한다. 다른 namespace의 인프라 로그는 원래 본문을 유지한다.

| 로그 종류 | 남기는 정보 | 제거하는 정보 |
|---|---|---|
| `emr.audit` | event_type, action, outcome, reason_code, actor_role, correlation_id, job_id, logger/level | 원문 message, 환자·진료 식별자, stack_trace 등 나머지 속성 |
| `llm-gateway` | provider/model/caller, outcome, attempts, upstreamStatus, 토큰 수·지연·비용, logger/level/error.type | failureDetail, message 등 나머지 속성 |
| 진단 계약 v1을 만드는 계측 앱 | `diagnostic`: 고정 오류 코드, SQL 상태/번호, 안전한 스택/코드 위치, 단계·UUID job·시도 횟수 | 원문 요청·응답·예외 메시지·소스 줄·절대 경로 |
| 그 외 앱 로그 | logger_name/logger, level, error.type | 원문 요청·응답·스택과 나머지 속성 |

본문은 진단 계약이 있으면 `EMR - <고정 오류 코드>`, 없으면 `EMR log - structured fields only`로 치환하고
`observability.body_redacted=true`를 남긴다. 파싱된 OTLP Trace ID·Span ID와
Kubernetes 리소스 정보는 유지한다. 안전한 스택은 Datadog `error.stack`, 예외 타입은
`error.kind`에 기록하고, `error_type`이 있는 예외 로그에 한해 고정 오류 코드를
`error.message`에도 기록한다. 일반 Worker 원문 대신
`diagnostic.job_id`, `stage`, `attempt`, `retry_count`로 조사한다.

계약 객체는 `bitcomputer`의 spring-boot·prescription-api·certificate-api·validation-agent·
llm-gateway·xraygraph 컨테이너만 허용한다. schema와 등록된 code를 확인하고 객체 안의
필드도 allowlist로 제한한다. 임의 문자열의 개인정보를 알아서 판별하지 않으므로 EMR이
메시지/locals/소스 줄 없이 직접 구성하는 계약을 유지해야 한다. frontend·flask-radiology·
ArangoDB 및 구형 앱의 구조화되지 않은 원문은 계속 차단한다.

**배포 순서:** 이 Collector 설정을 먼저 반영하고, EMR의 safe diagnostic 변경으로 만든
이미지를 기존 이미지 태그 갱신 PR 절차로 반영한다. 어느 순서에서도 원문 차단은 유지되지만
양쪽이 적용돼야 새 진단 필드가 보인다. 이 PR 자체는 이미지 태그를 바꾸지 않는다.
Datadog에서 `@diagnostic.code:DB_CONSTRAINT`, `@diagnostic.job_id:<UUID>`로 조회하고
같은 Trace와 연결되는지 합성 환자로 확인한다. Gateway의 원문 예외/URL 제거는 유지한다.

이것은 승인한 필드만 내보내는 정책이며 임의의 개인정보를 찾아내는 탐지기는 아니다.
승인 필드에 자유 텍스트를 넣지 않는 앱 계약을 유지해야 한다. 상세 오류가 더 필요하면
원문 본문을 다시 열기보다 개인정보 없는 reason_code·stage 등 구조화 필드를 먼저 설계한다.
변환 오류는 `error_mode: propagate`로 전달하며 원문을 그대로 통과시키지 않는다.

## 동기화 후 확인

Application의 sync-wave는 자식 Collector 파드의 Ready 상태까지 보장하는 배포 장벽이
아니다. Node와 앱 설정을 같은 PR로 반영하면 앱이 먼저 롤아웃될 수 있으며,
Node 준비 전 초기 신호는 SDK의 제한된 버퍼·재시도 범위를 넘으면 유실될 수 있다.
앱 기동은 Collector 준비를 기다리지 않는다. 아래 확인이 끝난 뒤 업무 시나리오를 실행한다.

```bash
kubectl -n argocd get applications otel-gateway otel-node otel-cluster bitcomputer
kubectl -n observability rollout status daemonset/otel-node-agent --timeout=300s
kubectl -n observability get daemonset otel-node-agent
kubectl -n observability get pods -o wide
for app in spring-boot llm-gateway prescription-api certificate-api validation-agent xraygraph; do
  kubectl -n bitcomputer rollout status deployment/$app --timeout=300s
done
```

- DaemonSet의 DESIRED·CURRENT·READY가 일치하고 AI 노드에도 Node Collector가 배치됐는지 확인한다.
- 여섯 앱의 Pod에 `OTEL_EXPORTER_OTLP_ENDPOINT=http://$(HOST_IP):4317`이 노드 IP로
  확장되고, Java 앱에 agent 옵션이 반영됐는지 확인한다. 시크릿 값은 출력하지 않는다.
- 합성 환자로 로그인·조회·저장 및 비동기 작업을 실행한다. Datadog APM에서
  `env:prod service:spring-boot`의 새 요청을 찾고 내부 호출·DB Span을 확인한다.
- Trace와 같은 `trace_id`의 로그가 연결되는지, 원문 환자 정보 대신
  `observability.body_redacted`와 허용된 필드만 있는지 확인한다.
- AMQP의 발행·소비 Trace와 job_id 연결, Node·Cluster 메트릭의 마지막 수신 시각,
  Collector의 전송 실패·큐 적체도 확인한다. 과거 데이터가 보이는 것만으로 성공 판정하지 않는다.

저장소 테스트는 템플릿·설정과 합성 로그의 변환을 검증한다. 실제 EKS 롤아웃,
PrivateLink 통신, Datadog 수신은 위 절차로 별도 확인해야 한다.

## 되돌리기

1. prod의 `observability.enabled: false`를 먼저 반영하고 여섯 앱 롤아웃을 확인한다.
2. Node 수집도 중단할 때만 Node Application을 `argocd/staged/`로 옮긴다.
   root의 prune과 Application finalizer가 DaemonSet을 삭제한다.
3. Gateway·Cluster는 별도 소비자도 사용하므로 Node 중단만을 위해 끄지 않는다.

**Node를 켜 둔 채 로그 변환 processor만 제거하지 않는다.** 그러면 원문 앱 로그가
다시 외부로 전송된다. 차트 기본값 false로만 바꿔도 prod override true가 남으면 꺼지지 않는다.

## 재현 가능한 검증

기존 `chart.yml`의 `OTELCOL_VALIDATE=1` 테스트에서 동일한 0.160.0 Collector로
합성 로그를 입력하고 file exporter의 결과를 검사한다. AWS·Datadog에는 보내지 않는다.
로컬에서는 같은 버전의 실행 파일을 `OTELCOL_BINARY`로 지정할 수 있다.
이 테스트는 CRI 파싱 이후의 OTLP 레코드에 실제 운영 log pipeline의 transform을
적용하며 감사·LLM 필드 유지, 원문 제거, Trace/Span ID 유지, 인프라 로그 보존을 확인한다.
