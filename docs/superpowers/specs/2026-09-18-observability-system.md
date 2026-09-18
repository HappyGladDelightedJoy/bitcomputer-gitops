# 옵저버빌리티 시스템 — MQ 작업 계측, 데이터 정합성, 대시보드 전체 적용

날짜: 2026-09-18
관련 레포: bitcomputer-emr(앱 코드), bitcomputer-gitops(수집기·대시보드 보관), RDS(뷰)

## 1. 배경과 사실 확인

- MQ 는 RabbitMQ(Amazon MQ, `emr-platform-prod-mq`)다. SQS 는 Karpenter 인터럽션 큐뿐이다.
- 대시보드 `uht-xer-imz` 의 `mysql.*` 위젯과 `test_svc.integrity.total_recent` 는 prod 가 아니다.
  팀원 테스트 EC2(`env:test`, `host:test-mysql-primary`, Datadog Agent 7.83.1)가 보낸 값인데 `{*}` 로 그려 prod 처럼 보인다.
  `emr.availability.mysql.read_success` 도 코드 어디에도 없다.
- prod 쿼리 단위 계측은 이미 있다. Java agent JDBC 스팬이 `trace.mysql.query{service:spring-boot}` 를
  정규화 SQL(`resource_name`)별 hits·errors·distribution(퍼센타일 켜짐)으로 낸다.
- Java agent 의 OTLP 메트릭 경로가 살아 있다(`jvm.*`, `db.client.connections.*`, `http.server.request.duration` 수신 확인).
  앱이 `GlobalOpenTelemetry.getMeter(...)` 로 낸 메트릭은 node → gateway → Datadog 로 그대로 간다.
- 작업 상태 메트릭 셋(`emr.async_job.count|oldest_age|finished_5m`)은 cluster 수집기 `sql_query` 가
  `emr_observability` 뷰를 60초마다 읽어 만든다.
- 코드 빈틈
  - 처리시간 분포(p95·p99)를 내는 곳이 없다.
  - 재시도: `retry_count` 는 항상 0. 재전달 여부는 워커 로그에만 있다.
  - validation 결과 소비자(`ValidationJobResultConsumer`)에 종료 상태 가드가 없다. 중복 DONE 이면
    `validation_result` 가 중복 INSERT 된다. 모르는 jobId 는 예외를 던져 무한 requeue 위험이 있다.
    result INSERT 와 job UPDATE 가 한 트랜잭션이 아니다.
  - validation_job 스위퍼가 없다(이번 범위 밖, 대조 뷰로 보이게만 한다).
- 대시보드 `9vs-c9t-cci`(EKS 가용성)는 삭제됐다(404). 보관본은 gitops `observability/datadog/eks-availability.json`.

## 2. "옵저버빌리티 적용" 의 정의

모든 사용자 대시보드(2026-09-18 기준 6개)에 아래 여섯을 적용한다. 대상: `pi8-sdw-j8b` 핵심 업무 흐름,
`8d8-qpk-meu` 비동기 작업·MQ, `uht-xer-imz` 데이터 저장·전송 정합성, `epw-mvs-y48` 구성요소 상세,
`9dj-578-xh6` 접근 제어·감사, `ihh-6ek-rvc` Kubernetes Production.
(`xtf-9ia-rjx` 핵심 업무·접속과 `5xk-xvi-bt5` 선택 API 조사는 삭제됐다. 핵심 API 신호는 `pi8` 이 맡는다.)

| # | 항목 | 기준 |
|---|---|---|
| O1 | prod 범위 | 모든 쿼리에 `env:prod`(또는 prod 고유 태그). `{*}` 금지. test 환경 값 제거 |
| O2 | 알림 | 대시보드의 증상 신호마다 모니터. 대시보드 맨 위에 그 모니터들의 상태 위젯(`manage_status`, 태그 `dashboard:<slug>` 로 묶음) |
| O3 | 드릴다운 | 앱 신호 위젯에 `custom_links`: 같은 태그로 APM 트레이스, 로그, 서비스 페이지. 인프라 위젯은 해당 k8s 리소스·호스트로 |
| O4 | 변경 겹쳐 보기 | 시계열에 배포 표시(이미지 `version` 변경 이벤트). 소스는 구현 계획에서 확인(Argo 이벤트 또는 `emr.deploy.count`) |
| O5 | 읽는 순서 | 위에서 아래로 증상 → 원인. 맨 위 노트에 "이상하면 어디로 가나"(다음 대시보드·런북 링크) |
| O6 | 코드 보관 | 수정 뒤 JSON 을 gitops `observability/datadog/<slug>.json` 에 보관(id·tags 제거). 팀원 대시보드는 수정 전 원본도 보관 |

No Data 는 정상으로 치지 않는다(기존 `epw` 규칙). 모니터는 `notify_no_data` 를 신호 성격에 맞게 켠다.

## 3. A — MQ 작업 계측 (emr 코드)

### 3.1 메트릭

모두 Java(`apps/api`) 한 곳에서 낸다. 새 클래스 `observability/JobMetrics.java` 가 `GlobalOpenTelemetry.getMeter("bitcomputer.jobs")` 를 쓴다.

| 메트릭 | 종류 | 속성 | 기록 시점 |
|---|---|---|---|
| `emr.async_job.duration` (s) | histogram | `job_type`, `outcome`(done·failed), `phase`(queue_wait·run·total) | 결과 소비자가 job 을 처음 종료 상태로 바꿀 때. 값은 job 의 `created_at`·`started_at`·`completed_at` 차이 |
| `emr.async_job.redelivered` | counter | `job_type` | RUNNING 메시지의 `redelivered: true` |
| `emr.async_job.result_ignored` | counter | `job_type`, `reason`(already_terminal·job_not_found·out_of_contract) | 결과 메시지를 반영하지 않고 버릴 때 = 중복·늦은 결과 |
| `emr.async_job.publish` | counter | `job_type`, `outcome`(ok·failed) | 요청 발행 직후. save 와 publish 가 원자적이지 않아 발행 실패가 PENDING 잔류의 원인 |

- histogram 버킷은 작업 시간대에 맞춘다: 0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1200 s
  (`setExplicitBucketBoundariesAdvice`). Datadog exporter 가 distribution 으로 바꾼다. 퍼센타일은 버킷 근사값이다.
- Datadog 에서 `emr.async_job.duration` 의 퍼센타일(advanced query)을 켜야 p95·p99 가 나온다(UI 한 번).
- 속성에 jobId·환자 정보는 넣지 않는다(카디널리티·PHI).

### 3.2 동작 수정 (validation 결과 소비자)

certificate 소비자와 같은 규칙으로 맞춘다.
- 이미 DONE/FAILED 인 job 에 온 메시지는 반영하지 않는다. `AuditEvents.linkDeniedForJob(..., "JOB_ALREADY_TERMINAL", ...)` + `result_ignored`.
- 모르는 jobId 는 예외 대신 감사 이벤트 + `result_ignored{reason:job_not_found}` 후 버린다(requeue 없음).
- 계약 밖 status 는 `out_of_contract` 로 버린다.
- `consume` 을 `@Transactional` 로 묶어 result INSERT 와 job UPDATE 를 원자적으로 만든다.

### 3.3 워커 계약 확장

`services/validation-agent/app/rabbit_worker.py`, `services/prescription/certificate_worker.py` 의 RUNNING 메시지에
`"redelivered": bool(method.redelivered)` 를 더한다. 필드가 없으면 Java 는 false 로 본다(구 이미지 호환).
Python 쪽 MeterProvider 는 추가하지 않는다.

### 3.4 테스트

- Java: `opentelemetry-sdk-testing` 을 testImplementation 에 추가, `InMemoryMetricReader` 로 기록값 검증.
  `ValidationJobResultConsumerTest` 신설(중복 DONE → result 1건, 모르는 jobId → 예외 없음, 재전달 카운트).
  기존 `CertificateJobResultConsumerTest` 에 `result_ignored` 검증 추가.
- Python: 두 워커 테스트에 RUNNING 메시지의 `redelivered` 필드 검증.

## 4. B — 데이터 정합성

세 층으로 나눈다. "저장 직후 재조회" 방식은 쓰지 않는다. 같은 JPA 트랜잭션 안에서는 캐시가 돌려주는 값이라 검증이 되지 않고 DB 부하만 는다.

### 4.1 쿼리 층 (코드 없음, 대시보드만)

`uht-xer-imz` 의 `mysql.*`(test) 위젯을 prod 신호로 바꾼다.
- `trace.mysql.query.hits|errors`, p95·p99 를 `resource_name:select_*|insert_*|update_*|delete_*` 로 나눠 표시
- 가장 느린·가장 많이 실패하는 쿼리 top list(드릴다운 → 해당 스팬)
- 커넥션 풀 `db.client.connections.usage|pending_requests|wait_time`
- RDS `aws.rds.*`(CPU, 메모리, 연결 수, 복제 지연)

### 4.2 대조 층 (DB 뷰 + sql_query)

`emr_observability.integrity_checks` 뷰 하나가 `(check_name, violation_count)` 행을 돌려준다. 건수만 나가고 PHI 는 없다.
FK 로 이미 막힌 관계(history→patient, history_diagnose→history, waiting→patient 등)는 검사하지 않는다.

| check_name | 뜻 |
|---|---|
| `validation_done_without_result` | DONE 인데 `result_id` 가 없거나 가리키는 `validation_result` 가 없음 |
| `validation_result_orphan` | 어느 job 도 가리키지 않는 `validation_result`(event_id=0) = 중복 INSERT 흔적 |
| `job_history_missing` | validation_job·certificate_job 의 `history_id` 가 `history` 에 없음(FK 없음) |
| `prescription_duplicate_code` | 같은 진료(`history_id`)에 같은 처방 `code` 가 2건 이상(앱 규칙은 있으나 unique 제약 없음) |
| `disease_duplicate_code` | 같은 진료에 같은 상병 `code` 가 2건 이상 |
| `validation_stuck` | PENDING·RUNNING 이 30분 넘음(스위퍼 없음) |
| `certificate_done_without_text` | DONE 인데 `medical_certificate` 가 비어 있음 |

- 메트릭 `emr.integrity.violations`(gauge, 속성 `check`). cluster 수집기에 `sql_query/integrity` 수신기를 따로 두고 `collection_interval: 300s`.
- `create-reader.sql` 에 뷰와 `GRANT SELECT ... TO otel_job_reader` 추가. `validate-queries.sql` 과 gitops 설정은 글자까지 같게(`test_observability.py`).
- 적용: README 2.2~2.4 절차(SSM 포트포워딩 + 마스터 계정)로 Claude 가 실행하고 GRANT·행 수를 확인한다.

### 4.3 도메인 규칙 층 (Java)

기존 수동 검증이 거절할 때 `emr.domain.rule_rejected{entity, rule}` counter 를 올린다.
- `history_diagnose`/`history_disease` 코드 중복 거절
- `waiting` 완료 후 상태 전이 거절
- `patient` 필수값 누락 거절

거절이 늘면 화면이나 연동 쪽 문제, 대조 뷰 위반이 늘면 저장 경로가 규칙을 우회한 것이다.

## 5. C — 대시보드별 적용 내용

| 대시보드 | 바꿀 것 | 모니터(초안, 임계값은 최근 7일 분포로 확정) |
|---|---|---|
| `8d8` 비동기 작업·MQ | 처리시간 p50·p95·p99(phase별), 재전달·무시된 결과·발행 실패, 기존 중복 쿼리 정리 | 전체시간 p95 급증, 실패 비율, 재전달 > 0 지속, 무시된 결과 > 0, pending 최고령 > 10분, consumer_count = 0 |
| `uht` 정합성 | 4.1 교체, 4.2·4.3 위젯, 설명의 SQS·Firehose 불일치 정리 | 정합성 위반 > 0(check별), 쿼리 오류율, 커넥션 대기, RDS CPU·메모리 |
| `pi8` 핵심 업무 흐름 | 단계마다 다음 대시보드 링크, 드릴다운 | API 5xx 비율, 핵심 API p95, ALB unhealthy, CloudFront 5xx |
| `epw` 구성요소 | 드릴다운, 모니터 상태 위젯 | Deployment 가용 < 요청 지속 |
| `9dj` 접근 제어 | 드릴다운(로그 검색) | CloudWatch 경보와 같은 조건, 알림 없이 상태 표시만(7절) |
| `ihh` Kubernetes | 드릴다운, 배포 겹쳐 보기 | Ready 부족 지속, Pending 지속, 재시작 급증, NotReady 노드 |

## 6. 배포 순서

1. gitops: 팀원 대시보드 원본 JSON 보관(O6).
2. emr PR: A(3절) + B 4.3. CI 가 이미지를 빌드하면 gitops 자동 PR(`automation/emr-prod-images`)을 병합해 롤아웃.
3. RDS: 뷰·GRANT 적용(4.2), 수집 계정으로 행 수 확인.
4. gitops PR: `sql_query/integrity` 수신기 + 쿼리 원문 + 테스트.
5. 검증: 검증 job·진단서 job 을 하나씩 만들어 `emr.async_job.duration`·`publish` 가 들어오는지, `emr.integrity.violations` 7행이 오는지 확인.
6. infra PR: Datadog 통합 역할에 SNS 토픽 `sns:Publish`(필요하면 KMS 키 정책). 2인 승인 apply 뒤 Datadog SNS 통합에 토픽 등록.
7. Datadog: 퍼센타일 켜기(UI), 대시보드 수정, 모니터 생성(MCP), 사용자가 AI 태그 제거, JSON 보관 PR.

## 7. 알림과 생성 방법 (결정됨)

- **알림 채널: SNS.** Datadog 모니터 메시지에 `@sns-<topic>` 을 넣어 기존 CloudWatch 경보 SNS 토픽
  (infra `modules/60-observability/50-delivery-alarms.tf` 의 `aws_sns_topic.alarms`)으로 보낸다.
  - Datadog Amazon SNS 통합에 토픽을 등록하고, Datadog 통합 역할(`emr-platform-prod-datadog-integration`)에
    그 토픽의 `sns:Publish` 를 준다. 토픽이 KMS 로 암호화돼 있으면 키 정책도 필요하다. infra PR + 2인 승인 apply.
  - `9dj` 의 조건은 CloudWatch 경보가 이미 같은 토픽으로 보낸다. Datadog 쪽은 알림 없이 상태 표시만 해 중복 알림을 막는다.
- **생성 방법: Datadog MCP.** 모니터·대시보드 수정 모두 MCP 로 한다. MCP 가 붙이는 `ai:created_with_ai` 태그는
  사용자가 UI 에서 지운다. 지운 뒤 JSON 을 gitops 에 보관한다(O6).
