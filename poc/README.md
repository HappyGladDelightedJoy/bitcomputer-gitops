# poc/

**2026-09-01 에 EKS 위에서 실제로 돌린 매니페스트다.** 목표 형상이 아니다.

`kubectl apply -f` 로 순서대로 올린다. ArgoCD 도 kustomize overlay 도 쓰지 않는다 —
이 단계의 질문은 "앱이 K8s 에서 도는가" 하나였다.

```bash
kubectl apply -f poc/00-base.yaml       # namespace · StorageClass · PVC
# Secret 은 파일이 아니라 명령으로 만든다 (아래)
kubectl apply -f poc/10-config.yaml     # ConfigMap
kubectl apply -f poc/20-arangodb.yaml   # ArangoDB + DB 생성 Job
kubectl apply -f poc/30-apps.yaml       # Deployment 8개 + Service
kubectl apply -f poc/40-gateway.yaml    # GatewayClass · Gateway · HTTPRoute
```

---

## 결과

전 경로가 ALB 를 통해 동작했다.

```
파드         9개 Ready
/healthz    200   frontend
/api/*      200   spring-boot (로그인 → 쿠키 → 인증 조회)
적재         disease 50,941 · diagnose 505,954
            visits 1,190 (합성 120) · X-ray 202건
```

---

## Secret 은 파일에 없다

값이 저장소에 들어가면 안 되므로 명령으로 만든다. RDS 비밀번호는 **AWS 가 생성해
Secrets Manager 에 넣은 것을 그대로 읽어 쓴다** — 사람이 고르지 않는다.

```bash
RDS_SECRET=$(aws rds describe-db-instances --db-instance-identifier <id> \
  --query 'DBInstances[0].MasterUserSecret.SecretArn' --output text)

kubectl -n bitcomputer create secret generic bitcomputer-secrets \
  --from-literal=MYSQL_PASSWORD="$(aws secretsmanager get-secret-value --secret-id "$RDS_SECRET" --query SecretString --output text | jq -r .password)" \
  --from-literal=SPRING_RABBITMQ_PASSWORD=... \
  --from-literal=RABBITMQ_PASSWORD=... \
  --from-literal=ARANGO_PASSWORD=... \
  --from-literal=ARANGO_ROOT_PASSWORD=... \
  --from-literal=JWT_SECRET=... \
  --from-literal=BOOTSTRAP_SUPERUSER_PASSWORD=... \
  --from-literal=LLM_API_KEY=""
```

> **`create secret` 을 다시 돌리면 통째로 덮어쓴다.** 키 하나만 바꾸려면
> `kubectl edit secret` 을 쓰거나 전체 키를 다시 준다.

목표 형상에서는 External Secrets Operator 가 이 일을 대신한다.

---

## 목표 형상과 다른 곳

| | PoC | 목표 |
|---|---|---|
| 클러스터 엔드포인트 | public (내 IP `/32`) | 완전 private |
| ALB | internet-facing | internal + CloudFront VPC Origin |
| VPC | eksctl 생성 | Terraform |
| NAT | Single | Regional |
| RDS | 단일 AZ, 백업 0일 | Multi-AZ, 7일 |
| AmazonMQ | 단일 인스턴스 | 클러스터 3노드 |
| 시크릿 | `kubectl create secret` | External Secrets Operator |
| 배포 | `kubectl apply` | ArgoCD + kustomize overlay |
| 태그 | `:poc` 가변 | `sha-<커밋7>` 불변 |
| LLM | `stub` | `real` |

**조일 때 다시 시험해야 한다.** private-only 에는 고유한 실패 모드가 있다 — VPC
엔드포인트 누락, 서브넷 태그, VPC Origin 의 NACL·IGW 요구.

---

## 여기 박혀 있는 환경 의존 값

`10-config.yaml` 과 `00-base.yaml` 에 이번 PoC 계정의 엔드포인트가 그대로 있다.

```
RDS         bitcomputer-poc.<...>.ap-northeast-2.rds.amazonaws.com
ElastiCache bitcomputer-poc.<...>.cache.amazonaws.com
AmazonMQ    b-<...>.mq.ap-northeast-2.on.aws
EFS         fs-<...>
```

**목표 형상에서는 Terraform 출력 → SSM Parameter Store → ESO 로 흐른다.** 이
디렉터리는 그때 지운다.

---

## PoC 가 드러낸 것

앱 레포 `Docs/14-poc-findings.md` 에 아홉 개를 정리했다. 이 매니페스트에 직접
반영된 것 넷.

**`30-apps.yaml` — SQUID initContainer.** 문서는 S3 에서 가중치를 받는다고 했는데
저장소에 `.pth` 가 없다. 그 디렉터리는 모델 정의 코드이고 이미 `flask-radiology`
이미지 안에 있어, 그 이미지를 initContainer 로 쓴다. **부모 디렉터리째** 넣어야
한다 — 로더가 `SQUID_MODEL_DIR` 의 부모를 AI_BackEnd 루트로 본다.

**`10-config.yaml` — MQ TLS.** AmazonMQ 는 `amqps` 5671 전용이다.
`RABBITMQ_SSL_ENABLED`(파이썬)와 `SPRING_RABBITMQ_SSL_ENABLED`(Spring) 둘 다
필요하다.

**`10-config.yaml` — `MYSQL_USER`.** 로컬은 `root` 인데 RDS 는 `emr_admin` 이다.
root 로 두면 접속 거부인데 오류 문구가 비밀번호 문제처럼 보인다.

**`20-arangodb.yaml` — `--experimental-vector-index`.** 이 플래그가 없으면 벡터
인덱스가 안 만들어지는데 **전부 정상으로 보인다** — 시딩 202건 성공, `/infer` 200,
검색도 결과를 낸다. 실제로는 brute-force cosine 으로 내려가고 그 사실은 로그
WARNING 에만 남는다. **기동 로그의 `vector_supported=True` 를 확인 항목에 넣는다.**

**`40-gateway.yaml` — `targetType: ip`.** 명시하지 않으면 `instance` 로 추론되고,
ClusterIP Service 라 ALB 가 아예 안 생긴다.

---

## 정리

놔두면 과금이 계속된다.

```bash
kubectl delete -f poc/40-gateway.yaml    # ALB 회수를 먼저 확인한다
kubectl delete namespace bitcomputer
eksctl delete cluster -f cluster.yaml    # infra 레포 eksctl/
# 그 뒤 RDS · ElastiCache · MQ · EFS · S3 삭제
```

**순서가 중요하다.** ALB 가 살아 있는 채로 VPC 를 지우면 ENI 의존 때문에 오래
매달린 뒤 실패한다.

---

## 2026-09-03 갱신

`00-base.yaml` `10-config.yaml` `20-arangodb.yaml` `30-apps.yaml` `40-gateway.yaml`
`50-seed-jobs.yaml` 을 오늘 실제로 클러스터에 돈 형상으로 다시 받았다. 위 본문은
2026-09-01 시점 서술이라 아래와 차이가 난다.

- **이미지가 Docker Hub 개인 계정이 아니라 ECR 에서 온다.** 전부
  `987622176301.dkr.ecr.ap-northeast-2.amazonaws.com/emr/*` 다. 위 "이미지 태그
  규칙" 절의 `docker.io/cuhun/...` 는 그 시점 서술로 남겨 두고 여기서 정정한다.
- **`llm-gateway` 가 IRSA + Bedrock Converse 로 실제 추론을 돈다.** `LLM_PROVIDER`
  가 `stub` 이 아니라 `real` 이고, 업스트림은 `bedrock-converse`(서울 리전에
  `/openai/v1` 경로가 없어 OpenAI 호환 표면을 못 쓴다). SA 자격증명은 시크릿이
  아니라 IRSA 로 온다 — `30-apps.yaml` 의 `serviceAccountName: llm-gateway` 참고.
- **ArangoDB 이미지도 ECR 미러다** (`emr/mirror/arangodb:3.12`, Docker Hub 원본이
  아니다).
- **서비스별 `TargetGroupConfiguration` 이 헬스체크 경로를 각각 지정한다**
  (`40-gateway.yaml`) — 기본 `/` 로 두면 spring-boot 는 401, xraygraph 는 404 를
  내 타깃이 계속 unhealthy 로 남는다.
