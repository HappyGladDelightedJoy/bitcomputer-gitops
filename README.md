# bitcomputer-gitops

BitComputer EMR 의 쿠버네티스 매니페스트. **ArgoCD 가 이 레포를 본다.**

설계 근거는 앱 레포의 `Docs/09`~`13` 에 있다.

---

## 왜 앱 소스와 분리하나

**봇이 하루에 수십 번 태그 커밋을 쌓는다.** 앱 소스 이력에 섞이면 리뷰가
불가능해진다. ArgoCD deploy key 범위도 매니페스트로 좁힐 수 있다.

**분리의 실체는 디렉터리가 아니라 크리덴셜이다.**

```
앱 CI       레지스트리 write + 이 레포 write.  클러스터 접근 불가
인프라 CI    AWS OIDC.                        레지스트리 접근 불가
이 레포      권한 없음. ArgoCD 가 read-only deploy key 로 pull
```

**앱 CI 워크플로에 `kubectl` 도 kubeconfig 도 넣지 않는다.** 클러스터에 닿는 것은
ArgoCD 뿐이다.

---

## 구조

```
bootstrap/                  손으로 한 번만 적용한다
  argocd-values.yaml        helm install 용
  root-app.yaml             app-of-apps. 이후는 ArgoCD 가 스스로 관리

apps/<service>/base/        환경 공통. Deployment · Service · kustomization
overlays/
  dev/                      CI 가 자동으로 태그를 올린다
  prod/                     PR 로 승격한다
  gcp-dr/                   AI 없는 3-tier
```

---

## 지금은 PoC 다

**아래 규칙은 목표이고, 지금 매니페스트는 그것을 따르지 않는다.**

```
레지스트리   docker.io/cuhun        개인 계정, public
태그        :poc                   가변. 같은 태그를 덮어쓴다
CI          없다. 손으로 빌드·푸시한다
ArgoCD      아직 안 쓴다. kubectl apply 로 올린다
```

**`:poc` 는 가변 태그라 아래 불변 태그 규칙을 어긴다.** 알고 하는 예외다 -
지금 목적은 "K8s 에서 도는가" 이고, 그 답이 나오면 `sha-<커밋7>` 로 되돌린다.

대가를 적어 둔다. **같은 태그를 덮어쓰면 매니페스트가 변하지 않으므로** 파드가
옛 이미지를 그대로 들고 있을 수 있다. PoC 동안에는 `kubectl rollout restart` 로
강제로 다시 당긴다. `imagePullPolicy: Always` 도 함께 쓴다.

---

## 이미지 태그 규칙 (목표)

```
sha-<커밋7>   매니페스트가 참조하는 유일한 태그. 불변
buildcache    빌드 캐시 전용. 배포에 쓰지 않는다
latest        만들지 않는다
```

**`latest` 를 쓰면 ArgoCD 가 "동기화됨" 이라 하는데 파드는 다른 이미지인 상황이
나온다.** 태그가 같으니 매니페스트는 변한 적이 없고, ArgoCD 는 그것을 정상으로
읽는다.

레지스트리는 `docker.io/cuhun/<이미지>` 다.

---

## 경로 → 이미지 매핑이 1:1 이 아니다

| 앱 레포 경로 | 이미지 | Deployment |
|---|---|---|
| `apps/api` | `spring-boot` | spring-boot |
| `apps/web` | `frontend` | frontend |
| `services/prescription` | **`prescription`** | **prescription-api, certificate-api** |
| `services/llm-gateway` | `llm-gateway` | llm-gateway |
| `services/validation-agent` | `validation-agent` | validation-agent |
| `services/xray-rag` | `xraygraph` | xraygraph |
| `services/radiology-legacy` | `flask-radiology` | flask-radiology |

**이미지 7개, Deployment 8개다.**

`prescription-api` 와 `certificate-api` 는 **같은 이미지에 `command` 만 다르다.**

```yaml
command: ["python", "-m", "uvicorn", "prescription_api:app", "--host", "0.0.0.0", "--port", "8001"]
command: ["python", "-m", "uvicorn", "certificate_api:app", "--host", "0.0.0.0", "--port", "5001"]
```

**이걸 이미지 둘로 나누면 한쪽이 조용히 낡는다.** 실제로 `certificate-api` 가
커밋 11개 뒤진 채 healthy 로 돌던 적이 있다 — 낡은 코드가 정상 동작할 뿐이라
증상으로 드러나지 않는다.

---

## DR overlay 는 이미지를 추가하지 않는다

**같은 이미지에 설정만 다르다.**

```
spring-boot   SPRING_PROFILES_ACTIVE=prod,dr   →  AI 엔드포인트 503,
                                                  RabbitMQ·ArangoDB 배선 비활성
frontend      설정 없음                        →  AI 버튼은 그대로 보이고,
                                                  누르면 서버가 503 과 문구로 답한다
```

DR 에 존재하는 Deployment 는 셋뿐이다 — `frontend`, `spring-boot`, 그리고 Cloud SQL
연결. 나머지 다섯과 ArangoDB 는 overlay 에 없다.

**프론트 이미지에 빌드 인자가 없다.** API 는 상대 경로로 부르고, AI 유무는 서버가
알린다. AWS·GCP·로컬이 같은 이미지를 쓴다 — 전제는 프론트와 API 가 같은 호스트명
아래 있는 것이다.

---

## 라우팅

Ingress 가 아니라 **Gateway API** 를 쓴다.

```
/*           frontend         3000
/api/*       spring-boot      8080
/storage/*   xraygraph        8000
```

**`/storage/*` 를 빠뜨리면 안 된다.** `xraygraph` 는 브라우저가 직접 읽는 경로를
갖는다(히트맵 PNG). ClusterIP 로만 두면 **분석은 되는데 이미지가 안 뜬다.**

나머지 다섯 서비스는 ClusterIP 로 클러스터 내부에서만 접근한다.

주의할 점.

- **AWS LB 컨트롤러 v2.13 이상**이라야 Gateway API 를 받는다
- **CRD 를 따로 설치**한다. 쿠버네티스에 내장돼 있지 않다
- 인증서·스킴 같은 ALB 고유 설정은 `LoadBalancerConfiguration` CRD 로 붙인다
- 네임스페이스를 넘는 라우팅은 `ReferenceGrant` 가 필요하다

---

## 헬스 경로

| 서비스 | 경로 |
|---|---|
| frontend | `/healthz` |
| spring-boot | `/actuator/health` |
| 파이썬 서비스 | `/health` |
| flask-radiology | `/api/ai/is_running` |

**프론트 헬스는 `/api` 밖에 있다.** `/api/*` 는 ALB 가 Spring 으로 보내므로, 그
아래 두면 공개 주소로 물었을 때 프론트가 아니라 Spring 이 답한다. readinessProbe 는
파드에 직접 붙어 우연히 맞고, 사람이 확인할 때만 어긋난다.

---

## 노드 그룹

| 그룹 | 인스턴스 | 워크로드 |
|---|---|---|
| `general` | `t3.medium` 2~4 | frontend, spring-boot, 경량 API 4개, ArangoDB |
| `ai` | `c6i.xlarge` 1~2 | xraygraph |

**taint/toleration 으로 가른다.** `xraygraph` 가 CPU 를 다 쓰는 동안 프론트가 같은
노드에 있으면 화면 응답이 같이 느려진다.

`t3` 가 버스터블이라는 것이 `ai` 를 c 계열로 둔 이유다. 추론은 짧고 굵게 CPU 를
전부 쓰는 작업이라 크레딧이 빠르게 마르고, 마른 뒤 성능은 예측이 어렵다.

---

## 적재 Job

**CI 에 클러스터 크리덴셜을 주지 않으려고 적재도 GitOps 로 돈다.**

```
엑셀 푸시 → ETL 실행 → etl 이미지 빌드(CSV 포함, sha 태그)
        → Job 매니페스트 bump(name: etl-load-<sha7>) → ArgoCD sync
        → Job 실행 → 건수 검증(다르면 실패)
```

**Job 이름에 sha 를 넣는다.** 그래야 데이터가 바뀔 때만 새 Job 객체가 생기고
ArgoCD 가 한 번만 실행한다. `ttlSecondsAfterFinished` 로 오래된 Job 을 정리한다.

**적재 Job 과 런타임 파드가 같은 ConfigMap 을 봐야 한다.** `USE_PSPNET_ROI` 가
코드와 배포 설정 양쪽에 기본값을 갖는데, 적재 스크립트가 그 설정을 거치지 않아
**저장 코퍼스와 질의가 서로 다른 기준 위에 놓였는데 양쪽 다 정상으로 보인** 적이
있다.

`import_to_arango.py` 는 기본이 truncate 다. 원본 적재 후 `--append` 로 합성
케이스를 다시 넣어야 하고, **순서가 뒤바뀌면 합성 120건이 사라진다.**

---

## 배포 전 확인

- [ ] 앱 CI 워크플로에 `kubectl` / kubeconfig / AWS 크리덴셜이 없다
- [ ] `latest` 태그를 참조하는 매니페스트가 없다
- [ ] `/storage/*` HTTPRoute 가 있다
- [ ] 적재 Job 과 런타임 파드가 같은 ConfigMap 을 본다
- [ ] StorageClass 가 붙이는 태그와 AWS Backup selection 조건이 같다
- [ ] Spring Service 이름이 `spring-boot` 이다 (프론트 rewrite 목적지가 이 이름이다)
- [ ] 프론트 Deployment 에 `NEXT_PUBLIC_*` 환경변수가 없다
