#!/usr/bin/env bash
# 인터넷이 있는 곳(노트북 · GitHub Actions 러너)에서 딱 한 번 손으로 돌린다.
# emr-platform-prod 클러스터 노드에는 NAT 가 없어 퍼블릭 레지스트리에 직접
# 닿지 못한다 — 여기서 ECR(emr/mirror/*, emr/mirror/*/*)로 미리 복사해 둔
# 것만 클러스터가 당길 수 있다.
#
# **이 스크립트는 실행하지 않는다.** (구현 검증 범위 밖 — 구축 순서 2번에서
# 사람이 돈다.) bash -n 문법 검사만 통과하면 된다.
#
# 멱등성: ECR 저장소가 IMMUTABLE 이라 같은 태그를 두 번 push 하면 실패한다.
# 그래서 push 전에 `aws ecr describe-images` 로 태그가 이미 있는지 먼저 본다.
set -euo pipefail

: "${AWS_REGION:=ap-northeast-2}"
: "${AWS_ACCOUNT_ID:=987622176301}"
ECR_HOST="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

# aws-cli 퍼블릭 이미지는 태그가 계속 갱신되는 latest 뿐이라, 미러 시점의
# 날짜를 태그로 고정한다. platform/argocd-ecr-credentials/cronjob.yaml 의
# image 태그와 이 값을 맞춰야 한다.
AWS_CLI_MIRROR_TAG="${AWS_CLI_MIRROR_TAG:-2026-09-03}"

log() { echo "[mirror-images] $*" >&2; }

# 이미지 저장소에 그 태그가 이미 있으면 0(있음), 없으면 1(없음)을 반환한다.
image_tag_exists() {
  local repo="$1" tag="$2"
  aws ecr describe-images \
    --region "$AWS_REGION" \
    --repository-name "$repo" \
    --image-ids imageTag="$tag" \
    >/dev/null 2>&1
}

# 소스 이미지를 pull/tag/push 한다. 태그가 이미 ECR 에 있으면 건너뛴다.
mirror_image() {
  local src="$1" repo="$2" tag="$3"
  local dest="${ECR_HOST}/${repo}:${tag}"

  if image_tag_exists "$repo" "$tag"; then
    log "skip (이미 있음): ${dest}"
    return 0
  fi

  log "pull ${src}"
  docker pull "$src"
  docker tag "$src" "$dest"
  log "push ${dest}"
  docker push "$dest"
}

# helm 차트를 OCI/HTTP 레포에서 받아 emr/mirror 로 다시 push 한다.
# ECR 은 OCI 전용이라 charts 도 emr/mirror 아래 하위 경로로 들어간다
# (예: emr/mirror/karpenter/karpenter).
mirror_chart_oci() {
  local src_oci="$1" version="$2" repo="$3"

  if image_tag_exists "$repo" "$version"; then
    log "skip (이미 있음): ${ECR_HOST}/${repo}:${version}"
    return 0
  fi

  local workdir
  workdir="$(mktemp -d)"
  log "helm pull ${src_oci} --version ${version}"
  helm pull "$src_oci" --version "$version" --destination "$workdir"
  local tgz
  tgz="$(find "$workdir" -maxdepth 1 -name '*.tgz' | head -n1)"
  log "helm push ${tgz} -> oci://${ECR_HOST}/${repo%/*}"
  helm push "$tgz" "oci://${ECR_HOST}/${repo%/*}"
  rm -rf "$workdir"
}

mirror_chart_repo() {
  local chart_name="$1" repo_url="$2" version="$3" dest_repo="$4"

  if image_tag_exists "$dest_repo" "$version"; then
    log "skip (이미 있음): ${ECR_HOST}/${dest_repo}:${version}"
    return 0
  fi

  local workdir
  workdir="$(mktemp -d)"
  log "helm pull ${chart_name} --repo ${repo_url} --version ${version}"
  helm pull "$chart_name" --repo "$repo_url" --version "$version" --destination "$workdir"
  local tgz
  tgz="$(find "$workdir" -maxdepth 1 -name '*.tgz' | head -n1)"
  log "helm push ${tgz} -> oci://${ECR_HOST}/emr/mirror"
  helm push "$tgz" "oci://${ECR_HOST}/emr/mirror"
  rm -rf "$workdir"
}

main() {
  log "ECR 로그인: ${ECR_HOST}"
  aws ecr get-login-password --region "$AWS_REGION" \
    | docker login --username AWS --password-stdin "$ECR_HOST"
  aws ecr get-login-password --region "$AWS_REGION" \
    | helm registry login --username AWS --password-stdin "$ECR_HOST"

  # ---- 이미지 ----------------------------------------------------------
  mirror_image "public.ecr.aws/karpenter/controller:1.14.1" \
    "emr/mirror/karpenter/controller" "1.14.1"

  mirror_image "registry.k8s.io/metrics-server/metrics-server:v0.9.0" \
    "emr/mirror/metrics-server" "v0.9.0"

  # external-secrets 는 controller·webhook·certController 셋 다 같은
  # 이미지(바이너리 하나, 서브커맨드로 갈림)를 쓴다. 한 번만 미러하면 된다.
  mirror_image "ghcr.io/external-secrets/external-secrets:v2.10.0" \
    "emr/mirror/external-secrets" "v2.10.0"

  # aws-load-balancer-controller 이미지는 이미 ECR 에 있다(콘솔로 만든 것).
  # 태그가 다르면 아래 줄의 주석을 풀고 확인한다.
  if image_tag_exists "emr/mirror/aws-load-balancer-controller" "v3.5.0"; then
    log "skip (이미 있음): ${ECR_HOST}/emr/mirror/aws-load-balancer-controller:v3.5.0"
  else
    mirror_image "public.ecr.aws/eks/aws-load-balancer-controller:v3.5.0" \
      "emr/mirror/aws-load-balancer-controller" "v3.5.0"
  fi

  # argo-cd 차트 10.7.0 의 appVersion. bootstrap/argocd-values.yaml 의
  # global.image.tag 와 값이 같아야 한다.
  mirror_image "quay.io/argoproj/argocd:v3.5.2" \
    "emr/mirror/argocd" "v3.5.2"

  # 같은 차트 버전이 기본으로 참조하는 redis 이미지. bootstrap/argocd-values.yaml
  # 의 redis.image 와 값이 같아야 한다. 도메인이 낯설어 보이지만 ECR Public
  # Gallery 의 별칭 도메인이 맞다(curl -I 로 302 → gallery.ecr.aws 확인됨).
  mirror_image "ecr-public.aws.com/docker/library/redis:8.6.4-alpine" \
    "emr/mirror/redis" "8.6.4-alpine"

  mirror_image "public.ecr.aws/aws-cli/aws-cli:latest" \
    "emr/mirror/aws-cli" "$AWS_CLI_MIRROR_TAG"

  # arangodb 는 이미 ECR 에 있다(콘솔로 만든 것 — infra 00-bootstrap README 의
  # import 안내를 본다).
  if image_tag_exists "emr/mirror/arangodb" "3.12"; then
    log "skip (이미 있음): ${ECR_HOST}/emr/mirror/arangodb:3.12"
  else
    mirror_image "docker.io/library/arangodb:3.12" \
      "emr/mirror/arangodb" "3.12"
  fi

  # ---- 차트 --------------------------------------------------------------
  # karpenter 는 OCI 로만 배포된다. 차트 버전이 앱 버전과 같다(1.14.1).
  mirror_chart_oci "oci://public.ecr.aws/karpenter/karpenter" "1.14.1" \
    "emr/mirror/karpenter/karpenter"

  # eks-charts 의 aws-load-balancer-controller 차트 버전은 v3 부터 앱 버전과
  # 그대로 같다 — 설계 문서 초안의 "1.14.x" 는 v2 계열 차트 버전이라 틀렸다.
  # eks-charts index.yaml 에서 appVersion: v3.5.0 항목의 version 이 3.5.0 임을
  # 확인했다.
  mirror_chart_repo "aws-load-balancer-controller" \
    "https://aws.github.io/eks-charts" "3.5.0" \
    "emr/mirror/aws-load-balancer-controller"

  mirror_chart_oci "oci://ghcr.io/external-secrets/charts/external-secrets" \
    "2.10.0" "emr/mirror/external-secrets"

  mirror_chart_repo "metrics-server" \
    "https://kubernetes-sigs.github.io/metrics-server/" "3.14.0" \
    "emr/mirror/metrics-server"

  log "완료"
}

main "$@"
