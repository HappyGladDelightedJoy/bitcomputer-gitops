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

Datadog → Dashboards → New Dashboard → 설정 → Import dashboard JSON 에 파일 내용을 붙여 넣는다.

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
