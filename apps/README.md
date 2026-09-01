# apps/

서비스마다 `base/` 하나. **`spring-boot` 가 완성된 예시**이고 나머지는 같은 모양이다.

```
apps/<service>/base/
  deployment.yaml
  service.yaml
  kustomization.yaml
```

`kubectl kustomize overlays/dev` 로 빌드가 되는지 확인하고 커밋한다.

---

## 남은 것

| 서비스 | 이미지 | 포트 | 헬스 | 노드 | 비고 |
|---|---|---|---|---|---|
| `frontend` | `frontend` | 3000 | `/healthz` | general | `NEXT_PUBLIC_*` 를 주지 않는다 |
| `prescription-api` | `prescription` | 8001 | `/health` | general | `command` 로 진입점 지정 |
| `certificate-api` | **`prescription`** | 5001 | `/health` | general | **위와 같은 이미지** |
| `llm-gateway` | `llm-gateway` | 8003 | `/health` | general | |
| `validation-agent` | `validation-agent` | 8002 | `/health` | general | MQ 컨슈머. HTTP 노출 없음 |
| `xraygraph` | `xraygraph` | 8000 | `/health` | **ai** | SQUID 가중치 initContainer |
| `flask-radiology` | `flask-radiology` | 5000 | `/api/ai/is_running` | ai | 현재 미사용 엔진 |

### `prescription` 하나로 Deployment 둘

**이미지를 나누지 않는다.** 나누면 한쪽이 조용히 낡는다 — 실제로 겪었다.

```yaml
# prescription-api
command: ["python", "-m", "uvicorn", "prescription_api:app", "--host", "0.0.0.0", "--port", "8001"]

# certificate-api
command: ["python", "-m", "uvicorn", "certificate_api:app", "--host", "0.0.0.0", "--port", "5001"]
```

### `xraygraph` 는 셋이 더 필요하다

**노드 그룹.** `nodeSelector: workload: ai` 와 toleration. CPU 를 전부 쓰는 동안
같은 노드의 프론트가 함께 느려진다.

**SQUID 가중치 initContainer.** S3 `models/squid_exp1_256_mask/model.pth` 를 받아
`emptyDir` 에 놓고 `SQUID_MODEL_DIR` 로 가리킨다. 로컬에서는 `radiology-legacy`
디렉터리를 바인드 마운트해 읽는데 **K8s 에는 그런 마운트가 없다.**

**체크섬을 검증한다.** 가중치가 바뀌었는데 이미지가 그대로면 `engineStatus` 는
여전히 `real` 인데 **모델이 다르다.**

**HTTPRoute `/storage/*`.** 브라우저가 히트맵 PNG 를 직접 읽는다. ClusterIP 로만
두면 분석은 되는데 이미지가 안 뜬다.

### ArangoDB

인클러스터 + EBS 다. **AWS 관리형 등가물이 없다.**

```
EBS CSI 동적 프로비저닝.  정적 PV 로 미리 만들지 않는다
topology.kubernetes.io/zone 노드 어피니티 + WaitForFirstConsumer
StorageClass 의 tagSpecification 이 AWS Backup selection 조건과 같아야 한다
```

**EBS 는 AZ 에 묶인다.** 노드 장애 시 같은 AZ 로 재스케줄되어야 한다.

---

## DR overlay 에 들어가는 것

`frontend`, `spring-boot` 둘뿐이다. 나머지 여섯과 ArangoDB·MQ 는 `resources` 목록에
아예 없다.

**둘 다 AWS 와 같은 이미지를 쓴다.** 차이는 `SPRING_PROFILES_ACTIVE=prod,dr`
한 줄이다.
