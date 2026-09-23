#!/usr/bin/env bash
# 인터넷이 있는 곳에서 돌린다. 평소에는 gitops 레포의 mirror 워크플로가
# 대신 돌린다(Actions > mirror > Run workflow). 노트북에서 직접 돌려도 결과는
# 같다 - 계정과 리전만 환경변수로 맞추면 된다.
# emr-platform-prod 클러스터 노드에는 NAT 가 없어 퍼블릭 레지스트리에 직접
# 닿지 못한다 — 여기서 ECR(emr/mirror/*, emr/mirror/*/*)로 미리 복사해 둔
# 것만 클러스터가 당길 수 있다.
#
# ArgoCD 는 EKS Capability(관리형)라 클러스터에 이미지가 없다 — argocd·redis·
# aws-cli 미러는 만들지 않는다(2026-09-04). ArgoCD 가 여기 미러 차트를 읽는
# 것은 Capability Role 의 ECR pull 권한으로, repo secret 없이 된다.
#
# 멱등성: ECR 저장소가 IMMUTABLE 이라 같은 태그를 두 번 push 하면 실패한다.
# 그래서 push 전에 `aws ecr describe-images` 로 태그가 이미 있는지 먼저 본다.
set -euo pipefail

: "${AWS_REGION:=ap-northeast-2}"
: "${AWS_ACCOUNT_ID:=642323425230}"
ECR_HOST="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

# ---- 버전 (여기 한 곳만 고친다) ----------------------------------------
# argocd/platform-*.yaml 의 targetRevision·image tag(OTel Collector 는 envs/prod/observability/*-values.yaml 의 image.tag)와 같아야 한다.
# scripts/check-mirror-versions.sh 가 CI 에서 대조한다. 갱신 정책은 README
# "미러 이미지 갱신".
KARPENTER_VERSION="1.14.1"          # 이미지 · 차트 같은 번호
EXTERNAL_SECRETS_IMAGE="v2.10.0"
EXTERNAL_SECRETS_CHART="2.10.0"
LBC_IMAGE="v3.5.0"
LBC_CHART="3.5.0"
ARANGODB_VERSION="3.12"
# OTel Collector 는 차트와 이미지 번호가 다르다 — 차트 0.173.1 의 appVersion 이
# 0.160.0 이고, 이미지는 contrib 배포판 0.160.0 이다(datadog exporter·connector 와
# sql_query 수신기가 contrib 에만 있다). 셋(node·cluster·gateway)이 같은 이미지를 쓴다.
OTEL_COLLECTOR_IMAGE="0.160.0"
OTEL_COLLECTOR_CHART="0.173.1"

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
  mirror_image "public.ecr.aws/karpenter/controller:${KARPENTER_VERSION}" \
    "emr/mirror/karpenter/controller" "${KARPENTER_VERSION}"

  # external-secrets 는 controller·webhook·certController 셋 다 같은
  # 이미지(바이너리 하나, 서브커맨드로 갈림)를 쓴다. 한 번만 미러하면 된다.
  mirror_image "ghcr.io/external-secrets/external-secrets:${EXTERNAL_SECRETS_IMAGE}" \
    "emr/mirror/external-secrets" "${EXTERNAL_SECRETS_IMAGE}"

  mirror_image "public.ecr.aws/eks/aws-load-balancer-controller:${LBC_IMAGE}" \
    "emr/mirror/aws-load-balancer-controller" "${LBC_IMAGE}"

  # 미러 갱신 시: 위 버전 변수 → 이 스크립트 실행 → argocd/platform-*.yaml 의
  # targetRevision·tag → CI 대조 통과 → 커밋. 옛 태그는 ECR 에 남겨 롤백 여지를 둔다.
  mirror_image "docker.io/library/arangodb:${ARANGODB_VERSION}" \
    "emr/mirror/arangodb" "${ARANGODB_VERSION}"

  # 업스트림은 멀티아키 인덱스지만 docker pull 은 러너 아키텍처(amd64) 하나만 받는다.
  # 노드가 전부 amd64 라 충분하다. digest 가 업스트림과 달라지므로 values 에 digest 를 적지 않는다.
  mirror_image "ghcr.io/open-telemetry/opentelemetry-collector-releases/opentelemetry-collector-contrib:${OTEL_COLLECTOR_IMAGE}" \
    "emr/mirror/otel-collector-contrib" "${OTEL_COLLECTOR_IMAGE}"

  # ---- 차트 --------------------------------------------------------------
  # karpenter 는 OCI 로만 배포된다. 차트 버전이 앱 버전과 같다(1.14.1).
  mirror_chart_oci "oci://public.ecr.aws/karpenter/karpenter" "${KARPENTER_VERSION}" \
    "emr/mirror/karpenter/karpenter"

  # eks-charts 의 aws-load-balancer-controller 차트 버전은 v3 부터 앱 버전과
  # 그대로 같다 — 설계 문서 초안의 "1.14.x" 는 v2 계열 차트 버전이라 틀렸다.
  # eks-charts index.yaml 에서 appVersion: v3.5.0 항목의 version 이 3.5.0 임을
  # 확인했다.
  mirror_chart_repo "aws-load-balancer-controller" \
    "https://aws.github.io/eks-charts" "${LBC_CHART}" \
    "emr/mirror/aws-load-balancer-controller"

  mirror_chart_oci "oci://ghcr.io/external-secrets/charts/external-secrets" \
    "${EXTERNAL_SECRETS_CHART}" "emr/mirror/external-secrets"

  # opentelemetry-collector 차트는 GitHub Pages HTTP 레포가 공식 배포처다. index.yaml 에서
  # 0.173.1 의 appVersion 이 0.160.0 인 것과 tgz sha256 이 ghcr OCI 사본과 같은 것을 확인했다.
  mirror_chart_repo "opentelemetry-collector" \
    "https://open-telemetry.github.io/opentelemetry-helm-charts" "${OTEL_COLLECTOR_CHART}" \
    "emr/mirror/opentelemetry-collector"

  log "완료"
}

main "$@"
