#!/usr/bin/env bash
# scripts/mirror-images.sh 의 버전 변수와 argocd/platform-*.yaml(OTel Collector Application 은
# argocd/ 또는 argocd/staged/, 이미지는 envs/prod/observability/*-values.yaml)이 가리키는
# 차트·이미지 버전이 같은지 대조한다. CI(chart.yml)와 손으로 돌린다.
#
# 어긋나면 어떤 일이 생기나: 스크립트가 미러한 태그와 Application 이 당기려는
# 태그가 달라 ECR 에 없는 버전을 참조 → ImagePullBackOff 또는 차트 pull 실패.
# 미러 갱신은 두 곳을 같이 고치는 작업이라(README "미러 이미지 갱신") 여기서 막는다.
set -euo pipefail

cd "$(dirname "$0")/.."

get_var() {
  # mirror-images.sh 에서 NAME="value" 한 줄을 읽는다.
  sed -n "s/^$1=\"\([^\"]*\)\".*/\1/p" scripts/mirror-images.sh
}

app_file() {
  # 켜기 전에는 argocd/staged/ 에, 켠 뒤에는 argocd/ 에 있다(argocd/staged/README.md).
  if [ -f "argocd/$1" ]; then echo "argocd/$1"; else echo "argocd/staged/$1"; fi
}

fail=0
check() {
  local what="$1" expected="$2" file="$3" pattern="$4"
  local actual
  if [ ! -f "$file" ]; then
    echo "::error::$what: $file 이 없다" >&2
    fail=1
    return 0
  fi
  actual="$({ grep -E "$pattern" "$file" || true; } | head -n1 | sed -E 's/.*:[[:space:]]*"?([^"[:space:]]+)"?.*/\1/')"
  if [ "$actual" != "$expected" ]; then
    echo "::error::$what: mirror-images.sh=$expected  $file=$actual" >&2
    fail=1
  else
    echo "ok  $what = $expected"
  fi
}

KARPENTER="$(get_var KARPENTER_VERSION)"
check "karpenter chart"          "$KARPENTER"                       argocd/platform-karpenter.yaml                    '^[[:space:]]*targetRevision:'
check "karpenter image"          "$KARPENTER"                       argocd/platform-karpenter.yaml                    '^[[:space:]]*tag:'
check "external-secrets chart"   "$(get_var EXTERNAL_SECRETS_CHART)" argocd/platform-external-secrets.yaml            '^[[:space:]]*targetRevision:'
check "external-secrets image"   "$(get_var EXTERNAL_SECRETS_IMAGE)" argocd/platform-external-secrets.yaml            '^[[:space:]]*tag:'
check "lbc chart"                "$(get_var LBC_CHART)"             argocd/platform-aws-load-balancer-controller.yaml '^[[:space:]]*targetRevision:'
check "lbc image"                "$(get_var LBC_IMAGE)"             argocd/platform-aws-load-balancer-controller.yaml '^[[:space:]]*tag:'
check "arangodb image"           "$(get_var ARANGODB_VERSION)"      charts/bitcomputer/values.yaml                    '^[[:space:]]*tag: "3\.'
check "otel-gateway chart"       "$(get_var OTEL_COLLECTOR_CHART)"  "$(app_file platform-otel-gateway.yaml)"          '^[[:space:]]*targetRevision:'
check "otel-gateway image"       "$(get_var OTEL_COLLECTOR_IMAGE)"  envs/prod/observability/gateway-values.yaml       '^[[:space:]]*tag:'
check "otel-node chart"          "$(get_var OTEL_COLLECTOR_CHART)"  "$(app_file platform-otel-node.yaml)"             '^[[:space:]]*targetRevision:'
check "otel-node image"          "$(get_var OTEL_COLLECTOR_IMAGE)"  envs/prod/observability/node-values.yaml          '^[[:space:]]*tag:'
check "otel-cluster chart"       "$(get_var OTEL_COLLECTOR_CHART)"  "$(app_file platform-otel-cluster.yaml)"          '^[[:space:]]*targetRevision:'
check "otel-cluster image"       "$(get_var OTEL_COLLECTOR_IMAGE)"  envs/prod/observability/cluster-values.yaml       '^[[:space:]]*tag:'

exit "$fail"
