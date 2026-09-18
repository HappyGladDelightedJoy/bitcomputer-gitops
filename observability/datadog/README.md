# Datadog 대시보드 정의

Datadog UI 에서 만든 대시보드를 JSON 으로 내보내 보관한다. Argo CD 는 `argocd/` 만 읽으므로 이 경로는 클러스터에 적용되지 않는다.

| 파일 | 대시보드 | 담당 |
|---|---|---|
| `eks-availability.json` | EKS 가용성·확장 | 동훈 |

## 규칙

- 읽는 순서는 증상 → 구간 → 자원 → 변경·수집 상태다. 위젯 제목 괄호에 늦음을 적는다(1분 = OTel Collector, 2~3분 = CloudWatch Metric Stream).
- 알람은 대시보드에서 정한 하나만 모니터로 만든다. EKS 가용성·확장은 "Ready 부족 지속" 하나다.
- 내보낼 때 대시보드 id·url·위젯 id 는 뺀다. `tags` 는 넣지 않는다.
- UI 에서 고쳤으면 다시 내보내 이 파일을 덮어쓴다. 이 파일을 먼저 고치고 UI 에 붙여 넣는 방향은 쓰지 않는다.

## 되살리기

Datadog → Dashboards → New Dashboard → 설정 → Import dashboard JSON 에 파일 내용을 붙여 넣는다. API 로는 `POST /api/v1/dashboard`.

모니터는 API `POST /api/v1/monitor` 로 만든다. MCP(`create_datadog_monitor` 등)로 만들면 `ai:created_with_ai` 태그가 자동으로 붙으니, 만든 뒤 Datadog UI 에서 그 태그를 지운다.

## 팀 대시보드 원본 (2026-09-18)

관측 변경을 적용하기 전, AP1 사이트에 있던 팀 대시보드 6개의 원본 정의를 `original/` 아래에 그대로 보관한다. 대시보드 id·url·위젯 id·태그는 위 규칙과 동일하게 뺐다.

| 파일 | 대시보드 id | 제목 |
|---|---|---|
| `original/core-flow.json` | `pi8-sdw-j8b` | EMR · 핵심 업무 흐름 |
| `original/async-jobs-mq.json` | `8d8-qpk-meu` | [EMR Prod] 비동기 처방 검증·진단서 생성 · 운영 개요 |
| `original/data-integrity.json` | `uht-xer-imz` | 데이터 저장·전송 정합성 (인프라 관측) |
| `original/components.json` | `epw-mvs-y48` | EMR · 구성요소 상세 조사 |
| `original/access-audit.json` | `9dj-578-xh6` | 접근 제어·감사 (CloudTrail · EKS Audit · KMS) |
| `original/k8s-overview.json` | `ihh-6ek-rvc` | Kubernetes Production |

이후 실제 반영된 버전은 `observability/datadog/<slug>.json` 으로 별도 저장한다.

## 팀 대시보드 현재 정의 (2026-09-18)

옵저버빌리티 적용 뒤 팀 대시보드 6개의 현재 정의를 아래 6개 파일에 보관한다. `id`·`url`·`author_*`·`created_at`·`modified_at`·`tags`(`ai:*` 포함)·위젯 `id` 는 뺐다. 단 `tabs` 가 있는 대시보드(core-flow, components)는 `tabs[].widget_ids` 가 가리키는 최상위 위젯 `id` 만 남겼다.

| slug | id | 제목 | 역할 | 파일 |
|---|---|---|---|---|
| core-flow | `pi8-sdw-j8b` | EMR · 핵심 업무 흐름 | 핵심 API·업무 흐름의 성공률·지연을 본다 | `core-flow.json` |
| async-jobs-mq | `8d8-qpk-meu` | [EMR Prod] 비동기 처방 검증·진단서 생성 · 운영 개요 | 비동기 작업 지연·완료와 MQ 적체를 본다 | `async-jobs-mq.json` |
| data-integrity | `uht-xer-imz` | 데이터 저장·전송 정합성 | RDS·ALB·HealthLake 로 데이터 저장·조회 정합성을 본다 | `data-integrity.json` |
| components | `epw-mvs-y48` | EMR · 구성요소 상세 조사 | 구성요소별 네이티브 메트릭·표·요청 증거로 상세 조사한다 | `components.json` |
| access-audit | `9dj-578-xh6` | 접근 제어·감사 (CloudTrail · EKS Audit · KMS) | 접근 거부·권한 변경·보안 경계 변경을 감지한다 | `access-audit.json` |
| k8s-overview | `ihh-6ek-rvc` | Kubernetes Production | 클러스터 전체 파드·노드 상태와 자원 사용을 본다 | `k8s-overview.json` |

## 모니터 (2026-09-18)

`[EMR prod]` 로 시작하는 모니터 22개(Synthetics 제외)를 대시보드 slug 별로 `monitors/<slug>.json` 에 보관한다. 각 원소는 `{name, type, query, message, tags}` 다. `id`·`creator`·`created_at`·`status`·`overall_state`·`ai:*` 태그는 뺐다. **`options`(임계값·평가 구간·no data 처리 등)는 검색 응답에 포함되지 않아 여기 없다 — 필요하면 Datadog UI 에서 확인한다.**

| 파일 | 모니터 | 알림 대상 |
|---|---|---|
| `monitors/core-flow.json` | CloudFront 5xx 비율, 핵심 API 5xx 비율, ALB 비정상 대상, 핵심 API p95 지연 | `@sns-emr-platform-prod-observability-alarms` |
| `monitors/async-jobs-mq.json` | MQ 소비자 없음, job 요청 발행 실패, 비동기 job 전체시간 p95, 비동기 job 실패, 비동기 job pending 최고령, 버려진 결과 메시지(중복·모르는 job), 브로커 재전달 발생 | `@sns-emr-platform-prod-observability-alarms` |
| `monitors/data-integrity.json` | RDS CPU, DB 읽기 확인 끊김, DB 쿼리 오류율, 데이터 정합성 위반, DB 커넥션 풀 대기 | `@sns-emr-platform-prod-observability-alarms` |
| `monitors/components.json` | Deployment 가용 파드 부족 지속 | `@sns-emr-platform-prod-observability-alarms` |
| `monitors/access-audit.json` | EKS 감사 Forbidden 급증 (표시 전용), CloudTrail AccessDenied 급증 (표시 전용) | 없음 — 알림은 CloudWatch 경보가 SNS 로 보내고, 이 둘은 대시보드 상태 표시용이다 |
| `monitors/k8s-overview.json` | 컨테이너 재시작 급증, 스케줄 불가 파드 지속, NotReady 노드 | `@sns-emr-platform-prod-observability-alarms` |

## 옵저버빌리티 기준 (O1~O6)

자세한 내용은 `docs/superpowers/specs/2026-09-18-observability-system.md` 참고.

- **O1 prod 범위** — 모든 쿼리에 `env:prod`(또는 prod 고유 태그). `{*}` 금지.
- **O2 모니터 상태 위젯** — 대시보드 맨 위에 그 대시보드 모니터들의 상태(`manage_status`, 태그 `dashboard:<slug>`)를 보여준다.
- **O3 드릴다운 링크** — 앱 신호 위젯에 같은 태그로 APM 트레이스·로그·서비스 페이지 `custom_links`, 인프라 위젯은 해당 k8s 리소스·호스트로.
- **O4 배포 표시** — 시계열에 배포(이미지 변경) 이벤트를 겹쳐 보여준다.
- **O5 증상→원인 순서** — 위에서 아래로 증상 → 원인. 맨 위 노트에 "이상하면 어디로 가나" 링크.
- **O6 JSON 보관** — 수정 뒤 정의를 이 경로에 `id`·`tags` 없이 보관한다.
