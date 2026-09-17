# 내부 가용성 검사와 브라우저 RUM 활성화

이 변경은 내부 HTTP·MySQL 검사와 frontend RUM 설정 전달 경로를 준비한다.
병합만으로 모든 대시보드가 채워지는 것은 아니다. Collector 설정은 Argo CD가
동기화해야 하고, 브라우저 데이터는 RUM SDK가 포함된 frontend 이미지와 별도 활성화가 필요하다.
Redis·MQ·EFS의 실제 업무 가용성 검사는 아래 범위 밖이다.

## Collector가 새로 수집하는 신호

`otel-cluster` 한 Pod가 60초마다 다음 네 가지를 확인한다. 새 Pod·ECR 저장소·미러
이미지·네트워크 엔드포인트·IAM 권한은 추가하지 않는다. 기존 contrib `0.160.0`과
upstream Collector Helm 차트 `0.173.1`을 그대로 사용한다.

| 검사 | 대상 | 알 수 있는 범위 | 알 수 없는 범위 |
|---|---|---|---|
| Frontend GET | `http://frontend.bitcomputer.svc.cluster.local:3000/healthz` | Collector에서 Service를 거친 HTTP 응답 | 브라우저 렌더링, 로그인, CloudFront·WAF·ALB |
| Spring GET | `http://spring-boot.bitcomputer.svc.cluster.local:8080/actuator/health` | Spring의 aggregate health 응답 | 개별 DB·Redis·MQ의 독립 가용성, 환자 저장 완료 |
| Xray GET | `http://xraygraph.bitcomputer.svc.cluster.local:8000/health` | Xray HTTP health 응답 | 추론 완료·모델 품질·파일 읽기 성공 |
| MySQL SELECT | 기존 `otel-db` 호스트·`otel-db-reader` 사용자로 `SELECT 1 AS available` | Collector 읽기 전용 계정의 TLS 연결·상수 SELECT 성공 | Spring 연결 풀, 쓰기·COMMIT·파일과 DB의 일치 |

HTTP timeout은 5초다. SQL은 기존 10초 timeout·연결 수 1 제한을 유지한다.
새 테이블 권한 없이 기존 사용자와 RDS CA를 쓰며, 기존 job 집계 SQL 세 개는 유지한다.
HTTP 응답 본문이나 업무 API를 수집·호출하지 않는다.

수집 경로는 `otel-cluster → otel-gateway:4317 → Datadog exporter → Datadog PrivateLink`다.
다음은 Collector가 내보내는 이름이다. Datadog 도착 시 이름·태그가 어떻게 정규화됐는지
Metrics Explorer에서 먼저 확인한 뒤 대시보드 쿼리를 연결한다. 설정 검증만으로 실제 수신을
확인했다고 표시하지 않는다.

| Collector 지표 | 타입·단위 | 식별 속성 | 해석 |
|---|---|---|---|
| `httpcheck.status` | non-monotonic cumulative sum, `1` | `http.url`, `http.method`, `http.status_class` | 해당 status class면 1, 아니면 0. 요청 건수 counter가 아니다 |
| `httpcheck.duration` | gauge, `ms` | `http.url` | 한 번의 health 요청 지연. 업무 p95가 아니다 |
| `httpcheck.error` | non-monotonic cumulative sum, `{error}` | `http.url`, `error.message` | 검사 전송·처리 오류 조사에 사용. 성공률의 분모로 쓰지 않는다 |
| `emr.availability.mysql.read_success` | gauge, `1` | `component:mysql`, `check_id:mysql-readonly-select-1`, `check_scope:collector_mysql_readonly` | SELECT가 성공했을 때만 1. 실패 시 0을 만들지 않는다 |

모든 신호에 cluster resource `k8s.cluster.name=emr-platform-prod`,
`deployment.environment.name=prod`가 추가된다. HTTP status의 `http.status_code`는
transform에서 제거한다. 실패 때 receiver가 이 속성을 생략하므로 성공과 실패가 서로
다른 시계열로 남는 것을 방지한다. status class와 method는 보존한다.
Datadog exporter의 non-monotonic sum 변환은 수신한 metric type과 실제 값을 확인한다.
`as_count()`·`rate()`로 무조건 바꾸거나 3시간 `max`를 현재 상태로 사용하지 않는다.

판정 시 대상별 **최신 샘플 시각과 값**을 함께 본다. 60초 수집에 대해 180초 이상의
미수신은 정상/장애 어느 쪽으로도 단정하지 않는 `미확인`이다. Datadog의 기본 gauge
보간으로 지난 성공값이 연장되지 않게 상태 쿼리에는 `fill(null)`을 검토한다.
2xx는 해당 내부 health 요청의 성공만 뜻한다. 3xx·4xx는 검사 경로·인증 설정을 먼저
확인한다. 5xx·연결 실패가 연속으로 관측되면 해당 검사 실패로 표시하되 서비스 전체
다운으로 확대하지 않는다. SELECT 샘플이 사라지면 Collector·전송·DB 오류를 함께 조사한다.

## frontend RUM 설정

브라우저 RUM은 OTel의 `observability.enabled`와 독립된 스위치다. 기본값은 꺼져 있고,
활성화할 때만 frontend 컨테이너에 네 환경변수를 넣는다. 공용 ConfigMap이나 다른 앱에는
넣지 않는다. 환경변수 자체가 Pod template에 있으므로 값이 바뀌면 frontend rollout이 발생한다.

```yaml
# envs/prod/values.yaml — RUM 포함 frontend 이미지 배포 후 별도 활성화 변경
observability:
  enabled: true
  rum:
    enabled: true
    applicationId: "<Datadog AP1 RUM application UUID>"
    clientToken: "<Datadog browser client token: pub...>"
    site: ap1.datadoghq.com
```

위 예시는 입력 안내이므로 placeholder 상태로 활성화하면 Helm이 거부한다. UUID가 아닌
applicationId, `pub`로 시작하지 않는 clientToken, AP1 이외 site도 렌더를 실패시킨다.
`apps.frontend.env`에 같은 RUM 이름을 중복 기입하면 거부한다.
**서버 API key·application key를 입력하지 않는다.** browser client token과 application ID는
브라우저에 공개되는 설정이다. 실제 값이 결정되기 전까지 이 PR의 기본값은 그대로 둔다.

생성되는 이름은 `RUM_ENABLED=true`, `RUM_APPLICATION_ID`, `RUM_CLIENT_TOKEN`, `RUM_SITE`다.
EMR의 `/observability/rum-config`가 이 값을 런타임에 읽는다. 이 경로는 `/api`가 아니므로
Gateway의 frontend 경로를 유지해야 한다. RUM SDK가 없는 기존 frontend 이미지에는
설정을 주입해도 브라우저 이벤트가 생기지 않는다.

RUM 데이터는 **사용자 브라우저 → Datadog AP1**로 간다. Pod의 NAT·인터넷 egress나
Collector PrivateLink가 이 전송을 대신하지 않는다. 사용자 단말의 네트워크·CSP·광고 차단
정책도 확인한다. EMR 구현의 샘플링·URL 허용 목록·개인정보 제거가 적용되므로 모든 클릭·
세션이 보이는 것은 아니다. 자동 클릭·세션 리플레이를 활성화하는 변경은 포함하지 않는다.

## 릴리스와 확인 순서

1. PR 검사를 통과한 뒤 GitOps 변경을 병합한다. Collector Application은 기존 upstream
   차트 `0.173.1`과 Git main values를 사용하므로 내부 검사 설정 동기화를 확인한다.
2. bitcomputer 차트의 새 frontend env 기능은 OCI 산출물이 필요하다. 차트 CI의
   `chart-v0.4.1` 발행과 ECR `emr/charts/bitcomputer:0.4.1` 존재를 확인한다.
   `Chart.yaml`과 Application targetRevision은 기존 CI 계약에 따라 같은 PR에서 올린다.
   Git 변경을 Argo CD가 먼저 읽으면 발행 완료 전 일시적 chart fetch 실패가 날 수 있다.
   이때 기존 실행 Pod는 유지되며, 게시 완료 후 Refresh/Sync한다. chart publish 실패는
   해결 전까지 새 frontend 설정을 활성화하지 않는다.
3. EMR의 RUM 구현을 병합한 뒤 이미지 CI·GitOps 이미지 태그 PR의 사람 병합·Argo CD
   rollout까지 확인한다. EMR PR 병합 자체는 prod 이미지 교체 완료가 아니다.
4. Datadog AP1 RUM application을 준비하고 위 `observability.rum` 값을 별도 설정한다.
   frontend rollout 뒤 브라우저를 새로고침한다. 설정 endpoint와 RUM Explorer에서
   새 세션/resource 수신, 정규화 URL, 환자 식별 정보 미포함, backend trace 연결을 확인한다.
5. 내부 검사 동기화 후 최소 3개 수집 주기를 확인한다. `otel-cluster` Ready와 로그,
   exporter queue/실패, Datadog 최신 timestamp를 함께 확인한다. 응답 없는 지표를
   대시보드 쿼리 문제인지 Collector 접속 실패인지 구분한다. DB 오류 검증을 위해 운영
   계정을 잠그거나 환자 데이터를 변경하지 않는다.

확인 명령(SSM/Bastion의 기존 kubectl 환경):

```bash
kubectl -n observability rollout status deployment/otel-cluster --timeout=5m
kubectl -n observability logs deployment/otel-cluster --since=10m --tail=200
kubectl -n bitcomputer rollout status deployment/frontend --timeout=5m
```

대시보드에는 조회 시각만이 아니라 **데이터 마지막 수신 시각**을 표시한다. Datadog에서
다음 네 지표와 세 내부 URL을 확인하고, 실제 태그·타입을 기록한다. 로컬 config validate는
운영 보안 그룹·DNS·권한·비밀번호·수신 API까지 검사하지 않는다.

롤백은 내부 검사 receiver·연결 processor·SELECT1 추가만 되돌리고 기존 job 집계는 유지한다.
RUM은 `observability.rum.enabled: false`로 되돌려 frontend rollout 후 브라우저를
새로고침한다. 이미 열린 페이지의 SDK는 재로드 전까지 기존 설정으로 동작할 수 있다.

## 아직 독립 가용성 검사가 없는 구간

| 구간 | 현재 자료로 볼 수 있는 것 | 이 PR에서 추가하지 않은 이유·다음 선택 |
|---|---|---|
| Redis | AWS 자원 메트릭, 계측된 실제 클라이언트 Span | cluster Collector에 Redis 자격증명 없음. `redis` receiver는 INFO 통계이며 앱 PING/업무 성공 증명이 아니다. 제한된 INFO 사용자와 TLS·접속 범위를 별도로 설계하거나 기존 앱 연결을 이용한 제한적 PING 계측 필요 |
| Amazon MQ | AWS 브로커 메트릭, job 집계·실제 AMQP Span | `rabbitmq` receiver는 Management API 통계. AMQPS publish/consume/ack 확인과 다름. monitoring 사용자·Management API 경로 검증 또는 격리된 테스트 큐의 전체 처리 검사가 필요 |
| EFS | AWS 파일시스템 메트릭, Kubernetes 마운트 이벤트 | Collector에 업무 PVC를 마운트하지 않음. AWS available은 앱 파일 read/write 성공이 아님. 실제 앱 마운트에서 환자 파일과 분리된 전용 marker 경로의 읽기/쓰기 검사를 별도 설계 |
| 브라우저 실제 업무 완료 | RUM 허용 목록의 HTTP resource·Trace | HTTP 성공만으로 DB COMMIT와 화면 반영의 일치를 증명하지 않음. 필요하면 개인정보 없는 명시적 업무 완료 이벤트 또는 저장 후 검증 추가 |

관련 원본: [HTTP receiver metadata](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.160.0/receiver/httpcheckreceiver/metadata.yaml),
[Redis receiver](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.160.0/receiver/redisreceiver/README.md),
[RabbitMQ receiver](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.160.0/receiver/rabbitmqreceiver/README.md).
