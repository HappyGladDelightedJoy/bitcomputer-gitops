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
