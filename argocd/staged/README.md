# argocd/staged/

**여기 있는 Application 은 클러스터에 만들어지지 않는다.** root Application
(`argocd/root-app.yaml`)은 `path: argocd` 의 바로 아래 파일만 읽는다 - directory
소스의 `recurse` 기본값이 false 라 하위 디렉터리는 보지 않는다. 그래서 병합해도
배포되지 않는다.

전제가 갖춰지기 전에 main에 올려 두어야 하는 Application을 둔다. 현재 관측
Application 여섯 개(기존 네 개와 객체 수집기 두 개)는 모두 `argocd/`에 있으며 이 경로에 보류된 Application은 없다.

`git mv argocd/staged/platform-<x>.yaml argocd/`로 활성화한다. 반대로 이 경로로
되돌리면 root가 Application을 prune하고, resource finalizer가 있으면 그 자원도
삭제한다. 파일 이동은 단순한 문서 정리가 아니다. namespace `observability`는
`Delete=false`라 남는다.

Node를 끌 때는 앱 계측을 먼저 끄고 롤아웃을 확인한다.
[관측 수집 확인·롤백 절차](../../docs/observability-activation.md)를 따른다.
객체 수집기 두 개의 중단은 [객체 수집 중단·되돌리기](../../docs/hostmap-validation.md#중단되돌리기)를 따른다.
`scripts/check-mirror-versions.sh`는 활성 경로와 staged 경로를 모두 확인한다.

## 주의

- root Application 에 `directory.recurse: true` 를 켜면 이 디렉터리가 **한꺼번에 배포된다.**
- git 소스 `repoURL` 은 argocd/ 의 다른 파일과 같아야 한다(`tests/test_observability.py` 가 어긋나면 막는다).
  재구축 때 infra `scripts/gitops_values.py` 가 `argocd/staged/*.yaml` 의 repoURL 과
  `platform/observability/otel-db.yaml` 의 `OTEL_DB_HOST` 도 맞춘다.
