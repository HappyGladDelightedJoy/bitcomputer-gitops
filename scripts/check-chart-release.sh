#!/usr/bin/env bash
# 차트 릴리스 일관성 검사.
#
# 두 가지를 본다.
#
#   1) argocd/platform-bitcomputer.yaml 의 차트 targetRevision 과
#      charts/bitcomputer/Chart.yaml 의 version 이 같은가.
#      어긋나면 ECR 에 올라간 차트와 Argo CD 가 당기는 버전이 달라진다 -
#      배포는 조용히 옛 차트로 계속 돌고 새 차트는 아무 데도 쓰이지 않는다.
#
#   2) (--changed-vs 를 줄 때) 차트를 고쳤는데 이미 발행된 버전을 그대로 두었나.
#      `chart-v<version>` 태그가 이미 있으면 그 버전은 ECR 에 있고, ECR 저장소는
#      IMMUTABLE 이라 같은 버전을 다시 밀 수 없다. PR 단계에서 막는다.
#
# 사람이 Chart.yaml 과 targetRevision 을 같은 PR 에서 올리게 만들고, 태그 생성과
# 발행은 chart.yml 이 병합 뒤에 알아서 한다.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
chart="${root}/charts/bitcomputer/Chart.yaml"
application="${root}/argocd/platform-bitcomputer.yaml"

version="$(sed -n 's/^version:[[:space:]]*//p' "$chart" | tr -d "\"' \r")"
[ -n "$version" ] || { echo "::error::Chart.yaml 에서 version 을 읽지 못했다"; exit 1; }

# sources 의 첫 항목(ECR 차트)이 chart: bitcomputer 다음 줄에 targetRevision 을 둔다.
# 두 번째 소스의 targetRevision 은 git main 이므로 여기서 집지 않는다.
target="$(awk '/chart:[[:space:]]*bitcomputer/ {found=1} found && /targetRevision:/ {print $2; exit}' "$application" | tr -d "\"' \r")"
[ -n "$target" ] || { echo "::error::Application 에서 차트 targetRevision 을 읽지 못했다"; exit 1; }

if [ "$version" != "$target" ]; then
  echo "::error::Chart.yaml version(${version}) 과 Application targetRevision(${target}) 이 다르다. 같은 PR 에서 함께 올린다"
  exit 1
fi
echo "ok  chart version = targetRevision = ${version}"

base=""
if [ "${1:-}" = "--changed-vs" ]; then
  base="${2:?--changed-vs 뒤에 비교할 ref 가 필요하다}"
fi
[ -n "$base" ] || exit 0

if ! git -C "$root" rev-parse --verify --quiet "$base" >/dev/null; then
  echo "::error::비교할 ref ${base} 를 찾지 못했다. checkout 에 fetch-depth: 0 이 필요하다"
  exit 1
fi

if git -C "$root" diff --quiet "${base}...HEAD" -- charts/bitcomputer; then
  echo "ok  차트 변경 없음 - 버전 상승 불필요"
  exit 0
fi

if git -C "$root" rev-parse --verify --quiet "refs/tags/chart-v${version}" >/dev/null; then
  echo "::error::차트를 고쳤는데 version 이 ${version} 그대로다. chart-v${version} 은 이미 발행됐고 ECR 저장소는 IMMUTABLE 이라 덮어쓸 수 없다. Chart.yaml version 과 Application targetRevision 을 함께 올린다"
  exit 1
fi
echo "ok  차트 변경 + 새 버전 ${version}"
