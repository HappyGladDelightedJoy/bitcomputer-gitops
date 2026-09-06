#!/usr/bin/env bash
# scripts/mirror-images.sh 의 버전 변수와 argocd/platform-*.yaml 이 가리키는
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

fail=0
check() {
  local what="$1" expected="$2" file="$3" pattern="$4"
  local actual
  actual="$(grep -E "$pattern" "$file" | head -n1 | sed -E 's/.*:[[:space:]]*"?([^"[:space:]]+)"?.*/\1/')"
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
check "metrics-server chart"     "$(get_var METRICS_SERVER_CHART)"  argocd/platform-metrics-server.yaml               '^[[:space:]]*targetRevision:'
check "metrics-server image"     "$(get_var METRICS_SERVER_IMAGE)"  argocd/platform-metrics-server.yaml               '^[[:space:]]*tag:'
check "external-secrets chart"   "$(get_var EXTERNAL_SECRETS_CHART)" argocd/platform-external-secrets.yaml            '^[[:space:]]*targetRevision:'
check "external-secrets image"   "$(get_var EXTERNAL_SECRETS_IMAGE)" argocd/platform-external-secrets.yaml            '^[[:space:]]*tag:'
check "lbc chart"                "$(get_var LBC_CHART)"             argocd/platform-aws-load-balancer-controller.yaml '^[[:space:]]*targetRevision:'
check "lbc image"                "$(get_var LBC_IMAGE)"             argocd/platform-aws-load-balancer-controller.yaml '^[[:space:]]*tag:'
check "arangodb image"           "$(get_var ARANGODB_VERSION)"      charts/bitcomputer/values.yaml                    '^[[:space:]]*tag: "3\.'

# Helm OCI 는 repoURL 뒤에 chart 이름을 붙인다. 버전이 같아도 경로가 다르면 실패한다.
mirror_repo=$(awk 'index($0, "mirror_chart_oci \"oci://public.ecr.aws/karpenter/karpenter\"") {
  getline; gsub(/[[:space:]\"]/, ""); print
}' scripts/mirror-images.sh)
argo_repo=$(awk '$1 == "repoURL:" { gsub(/\"/, "", $2); sub(/^[^/]*\//, "", $2); print $2 }' argocd/platform-karpenter.yaml)
argo_chart=$(awk '$1 == "chart:" { gsub(/\"/, "", $2); print $2 }' argocd/platform-karpenter.yaml)
if [ -z "$mirror_repo" ] || [ -z "$argo_chart" ] || [ "$argo_repo/$argo_chart" != "$mirror_repo" ]; then
  echo "::error::karpenter OCI 경로: mirror=$mirror_repo  ArgoCD=$argo_repo/$argo_chart" >&2
  fail=1
else
  echo "ok  karpenter OCI 경로 = $mirror_repo"
fi

exit "$fail"
