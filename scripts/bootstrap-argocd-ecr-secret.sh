#!/usr/bin/env bash
# ecr-mirror-repo · ecr-charts-repo repository secret 을 최초 1회 만든다.
# bastion 에서, kubectl 이 클러스터를 가리키게 해 두고 돌린다(구축 순서 7번,
# argocd-ecr-credentials CronJob 을 sync 하기 전에).
#
# **이 스크립트가 필요한 이유.** CronJob(platform/argocd-ecr-credentials/
# cronjob.yaml)은 이미 있는 secret 의 username·password 만 PATCH 한다 —
# secret 자체가 없으면 PATCH 대상이 없어 실패한다. type·url·enableOCI 같은
# "변하지 않는" 필드는 여기서 한 번만 정한다.
set -euo pipefail

: "${AWS_REGION:=ap-northeast-2}"
: "${AWS_ACCOUNT_ID:=987622176301}"
ECR_HOST="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
NAMESPACE="argocd"

log() { echo "[bootstrap-argocd-ecr-secret] $*" >&2; }

TOKEN="$(aws ecr get-login-password --region "$AWS_REGION")"
if [ -z "$TOKEN" ]; then
  log "aws ecr get-login-password 가 빈 값을 반환했다"
  exit 1
fi

create_secret() {
  local name="$1" url="$2"

  log "secret ${name} 생성 (url=${url})"
  kubectl create secret generic "$name" \
    --namespace "$NAMESPACE" \
    --from-literal=type=helm \
    --from-literal=url="$url" \
    --from-literal=name="$name" \
    --from-literal=enableOCI="true" \
    --from-literal=username=AWS \
    --from-literal=password="$TOKEN" \
    --dry-run=client -o yaml \
    | kubectl label -f - --local -o yaml argocd.argoproj.io/secret-type=repository \
    | kubectl apply -f -
}

create_secret ecr-mirror-repo "${ECR_HOST}/emr/mirror"
create_secret ecr-charts-repo "${ECR_HOST}/emr/charts"

log "완료. 6시간마다는 argocd-ecr-credentials CronJob 이 password 를 갱신한다."
