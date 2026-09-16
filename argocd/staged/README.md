# argocd/staged/

**여기 있는 Application 은 클러스터에 만들어지지 않는다.** root Application
(`argocd/root-app.yaml`)은 `path: argocd` 의 바로 아래 파일만 읽는다 - directory
소스의 `recurse` 기본값이 false 라 하위 디렉터리는 보지 않는다. 그래서 병합해도
배포되지 않는다.

전제가 갖춰지기 전에 main 에 올려 두어야 하는 Application 을 둔다. 지금은 관측
스택(OTel Collector) 넷이다.

| 파일 | Application | wave | 켜기 전 전제 |
|---|---|---|---|
| `platform-observability-resources.yaml` | `observability-resources` | 1 | Secrets Manager `emr-platform/prod/datadog`·`emr-platform/prod/observability-db` 에 값 |
| `platform-otel-gateway.yaml` | `otel-gateway` | 2 | 미러 `emr/mirror/otel-collector-contrib`·`emr/mirror/opentelemetry-collector`, infra `enable_datadog_privatelink=true` |
| `platform-otel-node.yaml` | `otel-node` | 3 | gateway 가 Healthy |
| `platform-otel-cluster.yaml` | `otel-cluster` | 3 | gateway 가 Healthy, emr `scripts/observability/create-reader.sql` 적용 |

## 켜는 법

```bash
git mv argocd/staged/platform-observability-resources.yaml argocd/
git mv argocd/staged/platform-otel-gateway.yaml argocd/
# gateway 가 Healthy 가 된 것을 보고 다음 PR 에서
git mv argocd/staged/platform-otel-node.yaml argocd/
git mv argocd/staged/platform-otel-cluster.yaml argocd/
```

옮긴 뒤에도 `scripts/check-mirror-versions.sh` 는 두 위치를 다 찾으므로 고칠 것이 없다.
끄는 것은 반대로 `argocd/staged/` 로 되돌리는 커밋 하나다 - root 가 Application 을
prune 하고, 네 Application 에 붙인 `resources-finalizer.argocd.argoproj.io` 가 그 자원까지
지운다. namespace `observability` 는 `Delete=false` 라 남는다.

## 주의

- root Application 에 `directory.recurse: true` 를 켜면 이 디렉터리가 **한꺼번에 배포된다.**
- git 소스 `repoURL` 은 argocd/ 의 다른 파일과 같아야 한다(`tests/test_observability.py` 가 어긋나면 막는다).
  재구축 때 infra `scripts/gitops_values.py` 가 `argocd/staged/*.yaml` 의 repoURL 과
  `platform/observability/otel-db.yaml` 의 `OTEL_DB_HOST` 도 맞춘다.
