# 옵저버빌리티 시스템 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** MQ 작업의 처리시간·재전달·중복을 계측하고, 데이터 정합성을 세 층으로 관측하고, 사용자 대시보드 6개 모두에 알림·드릴다운·배포 표시를 붙인다.

**Architecture:** 앱 메트릭은 Spring Boot 한 곳에서 OTel API(`GlobalOpenTelemetry`)로 내고 Java agent 가 OTLP 로 보낸다. 정합성 대조는 RDS 뷰 + cluster 수집기 `sql_query/integrity` 가 5분마다 읽는다. 대시보드·모니터는 Datadog MCP 로 고치고 JSON 을 gitops 에 보관한다. 알림은 기존 SNS 토픽으로 보낸다.

**Tech Stack:** Java 23 / Spring Boot 3.5 / OTel API(agent 2.31.1), Python 3.11(pika), MySQL 8.4 RDS, OTel Collector contrib `sql_query`, Terraform(aws), Datadog AP1.

설계: `docs/superpowers/specs/2026-09-18-observability-system.md`

## Global Constraints

- 사용자에게 보이는 설명·주석은 한국어. 코드 식별자·커밋 제목 prefix(feat/fix/docs)는 원문.
- 커밋·PR 에 AI 저작 표기(`Co-Authored-By: Claude`, `Generated with Claude Code`)를 넣지 않는다.
- 메트릭 속성에 jobId·환자 식별자·username 을 넣지 않는다. 허용 속성: `job_type`, `outcome`, `phase`, `reason`, `entity`, `rule`, `check`.
- 메트릭 이름: `emr.async_job.duration`, `emr.async_job.redelivered`, `emr.async_job.result_ignored`, `emr.async_job.publish`, `emr.domain.rule_rejected`, `emr.integrity.violations`.
- `outcome` 값: 완료 `done`·`failed`·`timeout`, 발행 `ok`·`failed`. `reason` 값: `already_terminal`·`job_not_found`·`out_of_contract`.
- emr SQL 원문(`scripts/observability/validate-queries.sql`)과 gitops `cluster-values.yaml` 의 `sql` 은 글자까지 같다.
- 비밀값을 화면에 찍지 않는다. infra apply 는 2인 승인 게이트를 우회하지 않는다.
- Datadog MCP 로 만든 객체의 `ai:created_with_ai` 태그는 사용자가 UI 에서 지운다. 지운 뒤에 JSON 을 보관한다.
- 작업 위치(워크트리)
  - emr: `C:\Users\kjbdd\Projects\EMR\.worktrees\emr-job-metrics` (브랜치 `feat/job-observability-metrics`, 이미 있음)
  - gitops: `C:\Users\kjbdd\Projects\EMR\.worktrees\gitops-obs-spec` (브랜치 `docs/observability-system-spec`, 이미 있음. 수집기·대시보드 보관도 여기)
  - infra: `C:\Users\kjbdd\Projects\EMR\.worktrees\infra-dd-sns` (Task 10 에서 만든다)

---

## 1부 — emr 앱 코드

### Task 1: JobMetrics 와 테스트용 MetricCapture

**Files:**
- Create: `apps/api/src/main/java/com/example/bitcomputer/observability/JobMetrics.java`
- Create: `apps/api/src/test/java/com/example/bitcomputer/observability/MetricCapture.java`
- Test: `apps/api/src/test/java/com/example/bitcomputer/observability/JobMetricsTest.java`

**Interfaces:**
- Produces:
  - `JobMetrics.completed(String jobType, String outcome, LocalDateTime createdAt, LocalDateTime startedAt, LocalDateTime completedAt)`
  - `JobMetrics.redelivered(String jobType)`
  - `JobMetrics.resultIgnored(String jobType, String reason)`
  - `JobMetrics.publish(String jobType, String outcome)`
  - 테스트용 `MetricCapture implements AutoCloseable` : `long sum(String metric, Attributes attrs)`, `List<Double> recorded(String metric, Attributes attrs)`(없으면 빈 목록), `List<Double> boundaries(String metric)`

- [ ] **Step 1: 의존성은 추가하지 않는다**

앱은 OTel API 만 가진다. `BusinessSpanTest.openTelemetrySdkIsNotOnTheClasspath`, `ObservabilityVersionsTest.buildPinsApiToTheAgent` 가 SDK 를 막는다. `build.gradle` 은 건드리지 않는다.

- [ ] **Step 2: MetricCapture 작성 (SDK 없이 API 인터페이스로 만든 가짜)**

```java
package com.example.bitcomputer.observability;

import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.api.OpenTelemetry;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.metrics.DoubleCounterBuilder;
import io.opentelemetry.api.metrics.DoubleGaugeBuilder;
import io.opentelemetry.api.metrics.DoubleHistogram;
import io.opentelemetry.api.metrics.DoubleHistogramBuilder;
import io.opentelemetry.api.metrics.LongCounter;
import io.opentelemetry.api.metrics.LongCounterBuilder;
import io.opentelemetry.api.metrics.LongHistogramBuilder;
import io.opentelemetry.api.metrics.LongUpDownCounterBuilder;
import io.opentelemetry.api.metrics.Meter;
import io.opentelemetry.api.metrics.MeterBuilder;
import io.opentelemetry.api.metrics.MeterProvider;
import io.opentelemetry.api.metrics.ObservableLongCounter;
import io.opentelemetry.api.metrics.ObservableLongMeasurement;
import io.opentelemetry.api.trace.TracerProvider;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.propagation.ContextPropagators;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Consumer;

/**
 * 테스트 동안만 GlobalOpenTelemetry 에 기록용 Meter 를 단다. 앱은 OTel API 만 가진다
 * (SDK 가 클래스패스에 있으면 안 된다 - BusinessSpanTest·ObservabilityVersionsTest 가드).
 * 그래서 {@link RecordingSpan} 처럼 API 인터페이스를 직접 구현한 가짜로 기록한다.
 * long 카운터와 double 히스토그램만 기록하고, 쓰지 않는 계기는 no-op Meter 에 맡긴다.
 * try-with-resources 로 쓰고, 닫으면 전역 상태를 다시 비운다.
 */
public final class MetricCapture implements AutoCloseable {
    private final Map<String, List<Recorded>> recordings = new ConcurrentHashMap<>();
    private final Map<String, List<Double>> boundaries = new ConcurrentHashMap<>();
    private final Meter noop = OpenTelemetry.noop().getMeter("noop");

    private record Recorded(double value, Attributes attributes) {}

    public MetricCapture() {
        GlobalOpenTelemetry.resetForTest();
        MeterProvider provider = name -> new MeterBuilder() {
            @Override public MeterBuilder setSchemaUrl(String schemaUrl) { return this; }
            @Override public MeterBuilder setInstrumentationVersion(String version) { return this; }
            @Override public Meter build() { return new RecordingMeter(); }
        };
        GlobalOpenTelemetry.set(new OpenTelemetry() {
            @Override public TracerProvider getTracerProvider() { return TracerProvider.noop(); }
            @Override public MeterProvider getMeterProvider() { return provider; }
            @Override public ContextPropagators getPropagators() { return ContextPropagators.noop(); }
        });
    }

    /** 카운터 합. 같은 속성 집합으로 더한 값만 센다. */
    public long sum(String metric, Attributes attributes) {
        return Math.round(recorded(metric, attributes).stream().mapToDouble(Double::doubleValue).sum());
    }

    /** 이 속성 집합으로 기록된 값들(기록 순서). 없으면 빈 목록. */
    public List<Double> recorded(String metric, Attributes attributes) {
        return recordings.getOrDefault(metric, List.of()).stream()
                .filter(r -> r.attributes().equals(attributes))
                .map(Recorded::value)
                .toList();
    }

    /** 히스토그램에 advice 로 준 버킷 경계. 없으면 빈 목록. */
    public List<Double> boundaries(String metric) {
        return boundaries.getOrDefault(metric, List.of());
    }

    private void record(String metric, double value, Attributes attributes) {
        recordings.computeIfAbsent(metric, k -> Collections.synchronizedList(new ArrayList<>()))
                .add(new Recorded(value, attributes));
    }

    @Override
    public void close() {
        GlobalOpenTelemetry.resetForTest();
    }

    private final class RecordingMeter implements Meter {
        @Override
        public LongCounterBuilder counterBuilder(String name) {
            return new LongCounterBuilder() {
                @Override public LongCounterBuilder setDescription(String description) { return this; }
                @Override public LongCounterBuilder setUnit(String unit) { return this; }
                @Override public DoubleCounterBuilder ofDoubles() { return noop.counterBuilder(name).ofDoubles(); }
                @Override public LongCounter build() {
                    return new LongCounter() {
                        @Override public void add(long value) { record(name, value, Attributes.empty()); }
                        @Override public void add(long value, Attributes attributes) { record(name, value, attributes); }
                        @Override public void add(long value, Attributes attributes, Context context) { record(name, value, attributes); }
                    };
                }
                @Override public ObservableLongCounter buildWithCallback(Consumer<ObservableLongMeasurement> callback) {
                    return noop.counterBuilder(name).buildWithCallback(callback);
                }
            };
        }

        @Override
        public DoubleHistogramBuilder histogramBuilder(String name) {
            return new DoubleHistogramBuilder() {
                @Override public DoubleHistogramBuilder setDescription(String description) { return this; }
                @Override public DoubleHistogramBuilder setUnit(String unit) { return this; }
                @Override public DoubleHistogramBuilder setExplicitBucketBoundariesAdvice(List<Double> bucketBoundaries) {
                    boundaries.put(name, List.copyOf(bucketBoundaries));
                    return this;
                }
                @Override public LongHistogramBuilder ofLongs() { return noop.histogramBuilder(name).ofLongs(); }
                @Override public DoubleHistogram build() {
                    return new DoubleHistogram() {
                        @Override public void record(double value) { MetricCapture.this.record(name, value, Attributes.empty()); }
                        @Override public void record(double value, Attributes attributes) { MetricCapture.this.record(name, value, attributes); }
                        @Override public void record(double value, Attributes attributes, Context context) { MetricCapture.this.record(name, value, attributes); }
                    };
                }
            };
        }

        @Override public LongUpDownCounterBuilder upDownCounterBuilder(String name) { return noop.upDownCounterBuilder(name); }
        @Override public DoubleGaugeBuilder gaugeBuilder(String name) { return noop.gaugeBuilder(name); }
    }
}
```

- [ ] **Step 3: 실패하는 테스트 작성**

```java
package com.example.bitcomputer.observability;

import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;

class JobMetricsTest {
    private static final AttributeKey<String> JOB_TYPE = AttributeKey.stringKey("job_type");
    private static final AttributeKey<String> OUTCOME = AttributeKey.stringKey("outcome");
    private static final AttributeKey<String> PHASE = AttributeKey.stringKey("phase");
    private static final AttributeKey<String> REASON = AttributeKey.stringKey("reason");

    private static Attributes duration(String type, String outcome, String phase) {
        return Attributes.of(JOB_TYPE, type, OUTCOME, outcome, PHASE, phase);
    }

    @Test
    void withoutSdkEveryCallIsANoop() {
        assertThatCode(() -> {
            JobMetrics.completed("validation", "done", LocalDateTime.now(), null, LocalDateTime.now());
            JobMetrics.redelivered("validation");
            JobMetrics.resultIgnored("validation", "already_terminal");
            JobMetrics.publish("validation", "ok");
        }).doesNotThrowAnyException();
    }

    @Test
    void completedRecordsThreePhasesInSeconds() {
        LocalDateTime created = LocalDateTime.of(2026, 9, 18, 10, 0, 0);
        try (MetricCapture capture = new MetricCapture()) {
            JobMetrics.completed("certificate", "done", created, created.plusSeconds(4), created.plusSeconds(34));

            assertThat(capture.recorded("emr.async_job.duration", duration("certificate", "done", "queue_wait"))).containsExactly(4.0);
            assertThat(capture.recorded("emr.async_job.duration", duration("certificate", "done", "run"))).containsExactly(30.0);
            assertThat(capture.recorded("emr.async_job.duration", duration("certificate", "done", "total"))).containsExactly(34.0);
            assertThat(capture.boundaries("emr.async_job.duration")).containsExactlyElementsOf(JobMetrics.DURATION_BUCKETS);
        }
    }

    @Test
    void missingStartSkipsWaitAndRunButKeepsTotal() {
        LocalDateTime created = LocalDateTime.of(2026, 9, 18, 10, 0, 0);
        try (MetricCapture capture = new MetricCapture()) {
            JobMetrics.completed("validation", "failed", created, null, created.plusSeconds(2));

            assertThat(capture.recorded("emr.async_job.duration", duration("validation", "failed", "queue_wait"))).isEmpty();
            assertThat(capture.recorded("emr.async_job.duration", duration("validation", "failed", "run"))).isEmpty();
            assertThat(capture.recorded("emr.async_job.duration", duration("validation", "failed", "total"))).containsExactly(2.0);
        }
    }

    @Test
    void negativeDurationIsDropped() {
        LocalDateTime created = LocalDateTime.of(2026, 9, 18, 10, 0, 0);
        try (MetricCapture capture = new MetricCapture()) {
            JobMetrics.completed("validation", "done", created, null, created.minusSeconds(1));
            assertThat(capture.recorded("emr.async_job.duration", duration("validation", "done", "total"))).isEmpty();
        }
    }

    @Test
    void countersCarryOnlyTheirAttributes() {
        try (MetricCapture capture = new MetricCapture()) {
            JobMetrics.redelivered("validation");
            JobMetrics.redelivered("validation");
            JobMetrics.resultIgnored("certificate", "job_not_found");
            JobMetrics.publish("certificate", "failed");

            assertThat(capture.sum("emr.async_job.redelivered", Attributes.of(JOB_TYPE, "validation"))).isEqualTo(2);
            assertThat(capture.sum("emr.async_job.result_ignored",
                    Attributes.of(JOB_TYPE, "certificate", REASON, "job_not_found"))).isEqualTo(1);
            assertThat(capture.sum("emr.async_job.publish",
                    Attributes.of(JOB_TYPE, "certificate", OUTCOME, "failed"))).isEqualTo(1);
        }
    }
}
```

- [ ] **Step 4: 실패 확인**

Run: `cd apps/api && ./gradlew test --tests 'com.example.bitcomputer.observability.JobMetricsTest'`
Expected: FAIL (컴파일 오류 `cannot find symbol: class JobMetrics`)

- [ ] **Step 5: JobMetrics 구현**

```java
package com.example.bitcomputer.observability;

import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import io.opentelemetry.api.metrics.DoubleHistogram;
import io.opentelemetry.api.metrics.LongCounter;
import io.opentelemetry.api.metrics.Meter;

import java.time.Duration;
import java.time.LocalDateTime;
import java.util.List;

/**
 * 비동기 job(처방 검증·진단서)의 처리시간과 재전달·중복을 메트릭으로 남긴다.
 *
 * <ul>
 *   <li>{@link BusinessSpan} 처럼 전역 OTel API 만 쓴다. Java agent 가 있으면 OTLP 로 나가고,
 *       없으면(compose·DR·테스트) no-op 이다.</li>
 *   <li>속성은 job 종류와 결과뿐이다. jobId·환자 식별자는 넣지 않는다(카디널리티·PHI).</li>
 *   <li>처리시간은 job 행의 시각 차이다. 세 시각 모두 Asia/Seoul 벽시계라 차이는 시간대와 무관하다.</li>
 * </ul>
 */
public final class JobMetrics {
    static final String SCOPE = "bitcomputer.jobs";
    /** 작업은 수 초에서 수 분이다. 에이전트 기본 버킷(최대 10s)으로는 p95 가 잘린다. */
    static final List<Double> DURATION_BUCKETS =
            List.of(0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0, 300.0, 600.0, 1200.0);

    private static final AttributeKey<String> JOB_TYPE = AttributeKey.stringKey("job_type");
    private static final AttributeKey<String> OUTCOME = AttributeKey.stringKey("outcome");
    private static final AttributeKey<String> PHASE = AttributeKey.stringKey("phase");
    private static final AttributeKey<String> REASON = AttributeKey.stringKey("reason");

    private JobMetrics() {}

    /**
     * job 이 처음 종료 상태(done·failed·timeout)가 될 때 한 번 부른다.
     * 시작 시각이 없으면(RUNNING 없이 끝남) 대기·실행 구간은 건너뛰고 전체만 남긴다.
     */
    public static void completed(String jobType, String outcome,
                                 LocalDateTime createdAt, LocalDateTime startedAt, LocalDateTime completedAt) {
        DoubleHistogram histogram = meter().histogramBuilder("emr.async_job.duration")
                .setUnit("s")
                .setDescription("비동기 job 처리시간(queue_wait: 생성→시작, run: 시작→종료, total: 생성→종료)")
                .setExplicitBucketBoundariesAdvice(DURATION_BUCKETS)
                .build();
        record(histogram, jobType, outcome, "queue_wait", createdAt, startedAt);
        record(histogram, jobType, outcome, "run", startedAt, completedAt);
        record(histogram, jobType, outcome, "total", createdAt, completedAt);
    }

    /** 워커가 브로커 재전달(redelivered)로 받은 요청. RUNNING 메시지의 redelivered 필드로 안다. */
    public static void redelivered(String jobType) {
        counter("emr.async_job.redelivered", "브로커가 다시 보낸 job 요청 수")
                .add(1, Attributes.of(JOB_TYPE, jobType));
    }

    /** 결과 메시지를 반영하지 않고 버림 = 중복·늦은 결과·모르는 job·계약 밖 status. */
    public static void resultIgnored(String jobType, String reason) {
        counter("emr.async_job.result_ignored", "반영하지 않고 버린 결과 메시지 수")
                .add(1, Attributes.of(JOB_TYPE, jobType, REASON, reason));
    }

    /** 요청 발행 결과. job 저장과 발행이 한 트랜잭션이 아니라 failed 는 PENDING 잔류로 이어진다. */
    public static void publish(String jobType, String outcome) {
        counter("emr.async_job.publish", "job 요청 발행 수")
                .add(1, Attributes.of(JOB_TYPE, jobType, OUTCOME, outcome));
    }

    private static void record(DoubleHistogram histogram, String jobType, String outcome, String phase,
                               LocalDateTime from, LocalDateTime to) {
        if (from == null || to == null) {
            return;
        }
        double seconds = Duration.between(from, to).toMillis() / 1000.0;
        if (seconds < 0) {
            return;
        }
        histogram.record(seconds, Attributes.of(JOB_TYPE, jobType, OUTCOME, outcome, PHASE, phase));
    }

    private static LongCounter counter(String name, String description) {
        return meter().counterBuilder(name).setUnit("{message}").setDescription(description).build();
    }

    /** 매번 전역에서 꺼낸다. 클래스 로딩 시점에 잡으면 테스트가 바꾼 전역을 보지 못한다. */
    private static Meter meter() {
        return GlobalOpenTelemetry.getMeter(SCOPE);
    }
}
```

- [ ] **Step 6: 통과 확인**

Run: `cd apps/api && ./gradlew test --tests 'com.example.bitcomputer.observability.JobMetricsTest'`
Expected: PASS (5 tests)

- [ ] **Step 7: 커밋**

```bash
git add apps/api/src/main/java/com/example/bitcomputer/observability/JobMetrics.java apps/api/src/test/java/com/example/bitcomputer/observability/MetricCapture.java apps/api/src/test/java/com/example/bitcomputer/observability/JobMetricsTest.java
git commit -m "feat(observability): 비동기 job 처리시간·재전달·중복 메트릭을 추가한다"
```

---

### Task 2: validation 결과 소비자 — 중복 가드·트랜잭션·메트릭

**Files:**
- Modify: `apps/api/src/main/java/com/example/bitcomputer/serviceImpl/ValidationJobResultConsumer.java` (consume 전체)
- Create: `apps/api/src/test/java/com/example/bitcomputer/serviceImpl/ValidationJobResultConsumerTest.java`

**Interfaces:**
- Consumes: Task 1 `JobMetrics.*`, `MetricCapture`
- Produces: 결과 메시지 계약 — RUNNING 메시지의 선택 필드 `redelivered`(boolean). 없으면 false.

- [ ] **Step 1: 실패하는 테스트 작성**

```java
package com.example.bitcomputer.serviceImpl;

import com.example.bitcomputer.Repository.ValidationJobRepository;
import com.example.bitcomputer.Repository.ValidationResultRepository;
import com.example.bitcomputer.entity.ValidationJob;
import com.example.bitcomputer.entity.ValidationJobStatus;
import com.example.bitcomputer.entity.ValidationResult;
import com.example.bitcomputer.observability.MetricCapture;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.Map;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class ValidationJobResultConsumerTest {
    private static final AttributeKey<String> JOB_TYPE = AttributeKey.stringKey("job_type");
    private static final AttributeKey<String> REASON = AttributeKey.stringKey("reason");
    private static final AttributeKey<String> OUTCOME = AttributeKey.stringKey("outcome");
    private static final AttributeKey<String> PHASE = AttributeKey.stringKey("phase");

    private ValidationJobRepository jobs;
    private ValidationResultRepository results;
    private ValidationJobResultConsumer consumer;
    private ValidationJob job;

    @BeforeEach
    void setUp() {
        jobs = mock(ValidationJobRepository.class);
        results = mock(ValidationResultRepository.class);
        consumer = new ValidationJobResultConsumer(jobs, results, new ObjectMapper());
        job = new ValidationJob();
        job.setJobId("v-1");
        job.setHistoryId(42);
        job.setStatus(ValidationJobStatus.PENDING);
        job.setCreatedAt(LocalDateTime.of(2026, 9, 18, 10, 0, 0));
        when(jobs.findByJobId("v-1")).thenReturn(Optional.of(job));
        when(jobs.save(any())).thenAnswer(inv -> inv.getArgument(0));
        when(results.save(any())).thenAnswer(inv -> {
            ValidationResult r = inv.getArgument(0);
            r.setId(7L);
            return r;
        });
    }

    private Map<String, Object> msg(String status) {
        Map<String, Object> m = new HashMap<>();
        m.put("jobId", "v-1");
        m.put("status", status);
        return m;
    }

    private Map<String, Object> done() {
        Map<String, Object> m = msg("DONE");
        m.put("result", Map.of("overallStatus", "PASS", "summary", "ok"));
        return m;
    }

    @Test
    void consumeIsTransactional() throws NoSuchMethodException {
        assertThat(ValidationJobResultConsumer.class.getMethod("consume", Map.class)
                .isAnnotationPresent(Transactional.class)).isTrue();
    }

    @Test
    void duplicateDoneInsertsOneResult() {
        try (MetricCapture capture = new MetricCapture()) {
            consumer.consume(done());
            consumer.consume(done());

            verify(results, times(1)).save(any());
            assertThat(job.getStatus()).isEqualTo(ValidationJobStatus.DONE);
            assertThat(job.getResultId()).isEqualTo(7L);
            assertThat(capture.sum("emr.async_job.result_ignored",
                    Attributes.of(JOB_TYPE, "validation", REASON, "already_terminal"))).isEqualTo(1);
        }
    }

    @Test
    void lateRunningDoesNotReopenFinishedJob() {
        consumer.consume(done());
        consumer.consume(msg("RUNNING"));
        assertThat(job.getStatus()).isEqualTo(ValidationJobStatus.DONE);
    }

    @Test
    void unknownJobIsDroppedWithoutException() {
        when(jobs.findByJobId("v-404")).thenReturn(Optional.empty());
        Map<String, Object> m = msg("DONE");
        m.put("jobId", "v-404");
        try (MetricCapture capture = new MetricCapture()) {
            assertThatCode(() -> consumer.consume(m)).doesNotThrowAnyException();
            verify(results, never()).save(any());
            assertThat(capture.sum("emr.async_job.result_ignored",
                    Attributes.of(JOB_TYPE, "validation", REASON, "job_not_found"))).isEqualTo(1);
        }
    }

    @Test
    void outOfContractStatusIsDropped() {
        try (MetricCapture capture = new MetricCapture()) {
            consumer.consume(msg("PAUSED"));
            assertThat(job.getStatus()).isEqualTo(ValidationJobStatus.PENDING);
            assertThat(capture.sum("emr.async_job.result_ignored",
                    Attributes.of(JOB_TYPE, "validation", REASON, "out_of_contract"))).isEqualTo(1);
        }
    }

    @Test
    void redeliveredRunningIsCounted() {
        Map<String, Object> m = msg("RUNNING");
        m.put("redelivered", true);
        try (MetricCapture capture = new MetricCapture()) {
            consumer.consume(m);
            consumer.consume(msg("RUNNING"));
            assertThat(capture.sum("emr.async_job.redelivered", Attributes.of(JOB_TYPE, "validation"))).isEqualTo(1);
        }
    }

    @Test
    void doneRecordsDuration() {
        try (MetricCapture capture = new MetricCapture()) {
            consumer.consume(msg("RUNNING"));
            consumer.consume(done());
            assertThat(capture.recorded("emr.async_job.duration",
                    Attributes.of(JOB_TYPE, "validation", OUTCOME, "done", PHASE, "total"))).isNotEmpty();
        }
    }

    @Test
    void failedRecordsDurationWithFailedOutcome() {
        try (MetricCapture capture = new MetricCapture()) {
            consumer.consume(msg("FAILED"));
            assertThat(job.getStatus()).isEqualTo(ValidationJobStatus.FAILED);
            assertThat(capture.recorded("emr.async_job.duration",
                    Attributes.of(JOB_TYPE, "validation", OUTCOME, "failed", PHASE, "total"))).isNotEmpty();
        }
    }
}
```

- [ ] **Step 2: 실패 확인**

Run: `cd apps/api && ./gradlew test --tests 'com.example.bitcomputer.serviceImpl.ValidationJobResultConsumerTest'`
Expected: FAIL — `consumeIsTransactional`, `duplicateDoneInsertsOneResult`(save 2회), `unknownJobIsDroppedWithoutException`(IllegalStateException) 등

- [ ] **Step 3: consume 교체**

`ValidationJobResultConsumer.java` 의 import 에 추가:

```java
import com.example.bitcomputer.observability.JobMetrics;
import org.springframework.transaction.annotation.Transactional;
import java.util.Objects;
```

클래스 javadoc 아래 설명에 한 문단 추가:

```java
 * <p>이미 DONE/FAILED 로 끝난 job 에는 뒤늦은 메시지를 반영하지 않는다(진단서 소비자와 같은 규칙).
 * 모르는 jobId 는 예외를 던지지 않고 버린다 - 던지면 기본 컨테이너 설정에서 무한 requeue 된다.
```

`consume` 메서드 전체를 아래로 바꾸고, 클래스 끝(`toJson` 앞)에 `ignore`·`finished` 를 더한다.

```java
    private static final String JOB_TYPE = "validation";

    @Transactional
    @RabbitListener(queues = "${validation.rabbitmq.result-queue:validation.prescription.result}")
    public void consume(Map<String, Object> message) {
        // 부모 컨텍스트는 에이전트 spring-rabbit 계측이 메시지 헤더에서 꺼낸다. 워커가 헤더를
        // 넣지 않으면(구 이미지) 이 소비 스팬은 새 트레이스로 시작한다.
        // last_error 는 워커가 보낸 문장이라 스팬 속성·로그에 넣지 않는다.
        String jobId = Objects.toString(message.get("jobId"), "");
        BusinessSpan.operation("validation_job.result");
        BusinessSpan.job(JOB_TYPE, jobId);
        Optional<ValidationJob> found = validationJobRepository.findByJobId(jobId);
        if (found.isEmpty()) {
            log.warn("모르는 검증 job 결과 - jobId={}", jobId);
            ignore("JOB_NOT_FOUND", "job_not_found", jobId);
            return;
        }
        ValidationJob job = found.get();
        String status = String.valueOf(message.getOrDefault("status", ""));
        if (job.getStatus() == ValidationJobStatus.DONE || job.getStatus() == ValidationJobStatus.FAILED) {
            log.info("이미 끝난 검증 job 결과 무시 - jobId={} status={}", jobId, status);
            ignore("JOB_ALREADY_TERMINAL", "already_terminal", jobId);
            return;
        }
        if ("RUNNING".equals(status)) {
            if (Boolean.TRUE.equals(message.get("redelivered"))) {
                JobMetrics.redelivered(JOB_TYPE);
            }
            job.setStatus(ValidationJobStatus.RUNNING);
            job.setStartedAt(LocalDateTime.now(SEOUL_ZONE));
            validationJobRepository.save(job);
            BusinessSpan.jobStatus("RUNNING");
            return;
        }
        if ("FAILED".equals(status)) {
            job.setStatus(ValidationJobStatus.FAILED);
            job.setLastError(String.valueOf(message.getOrDefault("error", "validation agent failed")));
            job.setCompletedAt(LocalDateTime.now(SEOUL_ZONE));
            validationJobRepository.save(job);
            BusinessSpan.jobStatus("FAILED");
            finished(job, "failed");
            return;
        }
        if (!"DONE".equals(status)) {
            log.warn("계약 밖 status - jobId={} status={}", jobId, status);
            ignore("STATUS_OUT_OF_CONTRACT", "out_of_contract", jobId);
            return;
        }

        @SuppressWarnings("unchecked")
        Map<String, Object> result = (Map<String, Object>) message.get("result");
        if (result == null) {
            job.setStatus(ValidationJobStatus.FAILED);
            job.setLastError("validation result payload is empty");
            job.setCompletedAt(LocalDateTime.now(SEOUL_ZONE));
            validationJobRepository.save(job);
            BusinessSpan.jobStatus("FAILED");
            BusinessSpan.failure("RESULT_PAYLOAD_EMPTY");
            finished(job, "failed");
            return;
        }

        ValidationResult validationResult = new ValidationResult();
        validationResult.setEventId(0L);
        validationResult.setHistoryId(job.getHistoryId());
        validationResult.setOverallStatus(String.valueOf(result.getOrDefault("overallStatus", "NEEDS_REVIEW")));
        validationResult.setSummary(String.valueOf(result.getOrDefault("summary", "")));
        validationResult.setResultJson(toJson(result));
        validationResult.setShouldNotifyDoctor(Boolean.TRUE.equals(result.get("shouldNotifyDoctor")));
        validationResult.setShouldBlockAutoPrescription(Boolean.TRUE.equals(result.get("shouldBlockAutoPrescription")));
        ValidationResult saved = validationResultRepository.save(validationResult);

        job.setStatus(ValidationJobStatus.DONE);
        job.setResultId(saved.getId());
        job.setLastError(null);
        job.setCompletedAt(LocalDateTime.now(SEOUL_ZONE));
        validationJobRepository.save(job);
        BusinessSpan.jobStatus("DONE");
        BusinessSpan.success();
        finished(job, "done");
        log.info("검증 job 결과 저장 완료 - {}", SafeDiagnostic.event(SafeDiagnostic.Code.JOB_COMPLETED)
                .job(jobId).stage(SafeDiagnostic.Stage.SAVE));
    }

    /** 사람이 아닌 결과 메시지가 job 과 맞지 않는 경우. 메시지는 버린다(requeue 없음). */
    private static void ignore(String reasonCode, String metricReason, String jobId) {
        AuditEvents.linkDeniedForJob("VALIDATION_JOB_RESULT", reasonCode, jobId);
        BusinessSpan.failure(reasonCode);
        JobMetrics.resultIgnored(JOB_TYPE, metricReason);
    }

    private static void finished(ValidationJob job, String outcome) {
        JobMetrics.completed(JOB_TYPE, outcome, job.getCreatedAt(), job.getStartedAt(), job.getCompletedAt());
    }
```

`ValidationResult` 엔티티의 id setter 이름이 `setId(Long)` 가 아니면(`@Data` 확인) 테스트 Step 1 의 `r.setId(7L)` 를 엔티티에 맞춘다.

- [ ] **Step 4: 통과 확인**

Run: `cd apps/api && ./gradlew test --tests 'com.example.bitcomputer.serviceImpl.ValidationJobResultConsumerTest'`
Expected: PASS (8 tests)

- [ ] **Step 5: 커밋**

```bash
git add apps/api/src/main/java/com/example/bitcomputer/serviceImpl/ValidationJobResultConsumer.java apps/api/src/test/java/com/example/bitcomputer/serviceImpl/ValidationJobResultConsumerTest.java
git commit -m "fix(validation): 끝난 job 에 온 결과를 버리고 저장을 한 트랜잭션으로 묶는다"
```

---

### Task 3: 진단서 소비자·스위퍼·두 발행 경로 메트릭

**Files:**
- Modify: `apps/api/src/main/java/com/example/bitcomputer/serviceImpl/CertificateJobResultConsumer.java` (`denyJob` 호출부, RUNNING·FAILED·DONE 분기)
- Modify: `apps/api/src/main/java/com/example/bitcomputer/serviceImpl/CertificateJobSweeper.java` (for 루프)
- Modify: `apps/api/src/main/java/com/example/bitcomputer/serviceImpl/CertificateJobService.java` (`start` 의 `convertAndSend`)
- Modify: `apps/api/src/main/java/com/example/bitcomputer/serviceImpl/AgentServiceImpl.java` (`recommendPrescription` 의 `convertAndSend`)
- Test: `apps/api/src/test/java/com/example/bitcomputer/serviceImpl/CertificateJobResultConsumerTest.java`, `CertificateJobSweeperTest.java`, `CertificateJobServiceTest.java`

**Interfaces:**
- Consumes: Task 1 `JobMetrics.*`, `MetricCapture`

- [ ] **Step 1: 실패하는 테스트 추가**

`CertificateJobResultConsumerTest` 에 import(`com.example.bitcomputer.observability.MetricCapture`, `io.opentelemetry.api.common.AttributeKey`, `io.opentelemetry.api.common.Attributes`)와 아래 테스트를 더한다.

```java
    private static final AttributeKey<String> JOB_TYPE = AttributeKey.stringKey("job_type");
    private static final AttributeKey<String> REASON = AttributeKey.stringKey("reason");
    private static final AttributeKey<String> OUTCOME = AttributeKey.stringKey("outcome");
    private static final AttributeKey<String> PHASE = AttributeKey.stringKey("phase");

    @Test
    void ignoredResultsAreCountedByReason() {
        when(repository.findByJobId("j-404")).thenReturn(Optional.empty());
        Map<String, Object> unknown = msg("DONE");
        unknown.put("jobId", "j-404");
        try (MetricCapture capture = new MetricCapture()) {
            consumer.consume(unknown);
            consumer.consume(msg("PAUSED"));
            job.setStatus(CertificateJobStatus.DONE);
            consumer.consume(msg("DONE"));

            assertThat(capture.sum("emr.async_job.result_ignored",
                    Attributes.of(JOB_TYPE, "certificate", REASON, "job_not_found"))).isEqualTo(1);
            assertThat(capture.sum("emr.async_job.result_ignored",
                    Attributes.of(JOB_TYPE, "certificate", REASON, "out_of_contract"))).isEqualTo(1);
            assertThat(capture.sum("emr.async_job.result_ignored",
                    Attributes.of(JOB_TYPE, "certificate", REASON, "already_terminal"))).isEqualTo(1);
        }
    }

    @Test
    void redeliveredRunningAndDoneDurationAreRecorded() {
        job.setCreatedAt(LocalDateTime.of(2026, 9, 18, 10, 0, 0));
        Map<String, Object> running = msg("RUNNING");
        running.put("redelivered", true);
        Map<String, Object> done = msg("DONE");
        done.put("result", Map.of("medicalCertificate", "소견", "llmStatus", "real"));
        try (MetricCapture capture = new MetricCapture()) {
            consumer.consume(running);
            consumer.consume(done);

            assertThat(capture.sum("emr.async_job.redelivered", Attributes.of(JOB_TYPE, "certificate"))).isEqualTo(1);
            assertThat(capture.recorded("emr.async_job.duration",
                    Attributes.of(JOB_TYPE, "certificate", OUTCOME, "done", PHASE, "run"))).isNotEmpty();
        }
    }
```

`CertificateJobSweeperTest` 에 아래를 더한다(기존 테스트의 repository mock·sweeper 생성 방식을 그대로 쓰고, stale job 하나를 돌려주는 기존 준비 코드를 재사용한다).

```java
    @Test
    void timedOutJobIsRecordedAsTimeout() {
        CertificateJob stale = new CertificateJob();
        stale.setJobId("s-1");
        stale.setStatus(CertificateJobStatus.PENDING);
        stale.setCreatedAt(LocalDateTime.of(2026, 9, 18, 10, 0, 0));
        when(repository.findByStatusInAndCreatedAtBefore(any(), any())).thenReturn(List.of(stale));
        try (MetricCapture capture = new MetricCapture()) {
            sweeper.sweep();
            assertThat(capture.recorded("emr.async_job.duration", Attributes.of(
                    AttributeKey.stringKey("job_type"), "certificate",
                    AttributeKey.stringKey("outcome"), "timeout",
                    AttributeKey.stringKey("phase"), "total"))).isNotEmpty();
        }
    }
```

`CertificateJobServiceTest` 에 아래를 더한다(기존 준비 코드의 `rabbitTemplate` mock 과 `service`·`request` 생성을 재사용한다).

```java
    @Test
    void publishOutcomeIsCounted() {
        try (MetricCapture capture = new MetricCapture()) {
            service.start(request, "doctor1");
            doThrow(new AmqpException("down")).when(rabbitTemplate).convertAndSend(anyString(), any(Object.class));
            assertThatThrownBy(() -> service.start(request, "doctor1")).isInstanceOf(AmqpException.class);

            AttributeKey<String> type = AttributeKey.stringKey("job_type");
            AttributeKey<String> outcome = AttributeKey.stringKey("outcome");
            assertThat(capture.sum("emr.async_job.publish", Attributes.of(type, "certificate", outcome, "ok"))).isEqualTo(1);
            assertThat(capture.sum("emr.async_job.publish", Attributes.of(type, "certificate", outcome, "failed"))).isEqualTo(1);
        }
    }
```

필요한 import: `org.springframework.amqp.AmqpException`, `static org.mockito.Mockito.doThrow`, `static org.mockito.ArgumentMatchers.anyString`, `static org.assertj.core.api.Assertions.assertThatThrownBy`. 파일에 이미 있는 이름은 중복으로 넣지 않는다. 기존 테스트가 다른 변수명을 쓰면 그 이름에 맞춘다.

- [ ] **Step 2: 실패 확인**

Run: `cd apps/api && ./gradlew test --tests 'com.example.bitcomputer.serviceImpl.CertificateJob*'`
Expected: 새 테스트 4개 FAIL(카운트 0, histogram null)

- [ ] **Step 3: 구현**

`CertificateJobResultConsumer` — import `com.example.bitcomputer.observability.JobMetrics`, 그리고:

```java
    private static final String JOB_TYPE = "certificate";
```

`denyJob` 를 메트릭 이유를 함께 받도록 바꾸고, 호출 세 곳을 고친다.

```java
    /** 사람이 아닌 결과 메시지가 job 과 맞지 않는 경우. 메시지는 기존대로 버린다. */
    private static void denyJob(String reasonCode, String metricReason, String jobId) {
        AuditEvents.linkDeniedForJob("CERTIFICATE_JOB_RESULT", reasonCode, jobId);
        BusinessSpan.failure(reasonCode);
        JobMetrics.resultIgnored(JOB_TYPE, metricReason);
    }
```

- `denyJob("JOB_NOT_FOUND", jobId)` → `denyJob("JOB_NOT_FOUND", "job_not_found", jobId)`
- `denyJob("JOB_ALREADY_TERMINAL", jobId)` → `denyJob("JOB_ALREADY_TERMINAL", "already_terminal", jobId)`
- `denyJob("STATUS_OUT_OF_CONTRACT", jobId)` → `denyJob("STATUS_OUT_OF_CONTRACT", "out_of_contract", jobId)`

RUNNING 분기 맨 앞:

```java
            if (Boolean.TRUE.equals(message.get("redelivered"))) {
                JobMetrics.redelivered(JOB_TYPE);
            }
```

FAILED 분기와 `result == null` 분기의 `repository.save(job);` 다음 줄, 그리고 DONE 의 마지막 `repository.save(job);` 다음 줄에 각각:

```java
            JobMetrics.completed(JOB_TYPE, "failed", job.getCreatedAt(), job.getStartedAt(), job.getCompletedAt());
```

(DONE 분기는 `"done"`)

`CertificateJobSweeper` for 루프의 `repository.save(job);` 다음 줄:

```java
            JobMetrics.completed("certificate", "timeout", job.getCreatedAt(), job.getStartedAt(), job.getCompletedAt());
```

`CertificateJobService.start` 의 `rabbitTemplate.convertAndSend(requestQueue, payload);` 를 교체:

```java
        try {
            rabbitTemplate.convertAndSend(requestQueue, payload);
        } catch (RuntimeException e) {
            JobMetrics.publish("certificate", "failed");
            throw e;
        }
        JobMetrics.publish("certificate", "ok");
```

`AgentServiceImpl.recommendPrescription` 의 `rabbitTemplate.convertAndSend(validationRequestQueue, payload);` 도 같은 모양으로 교체하되 job 종류는 `"validation"`. 두 파일에 `import com.example.bitcomputer.observability.JobMetrics;` 추가.

- [ ] **Step 4: 전체 api 테스트**

Run: `cd apps/api && ./gradlew test --init-script ../../.github/ci/exclude-known-failures.init.gradle`
Expected: BUILD SUCCESSFUL

- [ ] **Step 5: 커밋**

```bash
git add apps/api/src/main/java/com/example/bitcomputer/serviceImpl apps/api/src/test/java/com/example/bitcomputer/serviceImpl
git commit -m "feat(observability): 진단서 결과·타임아웃과 두 발행 경로를 job 메트릭으로 센다"
```

---

### Task 4: 도메인 규칙 거절 카운터

**Files:**
- Create: `apps/api/src/main/java/com/example/bitcomputer/observability/DomainRuleMetrics.java`
- Modify: `serviceImpl/HistoryDiagnoseServiceImpl.java` (`if (alreadyExists)` 블록), `serviceImpl/HistoryDiseaseServiceImpl.java` (`if (alreadyExists)` 블록), `serviceImpl/WaitingServiceImpl.java` (`"completed".equals(waiting.getState())` 두 곳), `serviceImpl/PatientServiceImpl.java` (`validateRequest`)
- Test: `apps/api/src/test/java/com/example/bitcomputer/observability/DomainRuleMetricsTest.java`

**Interfaces:**
- Consumes: Task 1 `MetricCapture`
- Produces: `DomainRuleMetrics.rejected(String entity, String rule)`

`entity`·`rule` 값(고정 목록): `history_diagnose`/`duplicate_code`, `history_disease`/`duplicate_code`, `waiting`/`already_completed`, `patient`/`required_field_missing`.

- [ ] **Step 1: 실패하는 테스트**

```java
package com.example.bitcomputer.observability;

import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;

class DomainRuleMetricsTest {
    @Test
    void noopWithoutSdk() {
        assertThatCode(() -> DomainRuleMetrics.rejected("patient", "required_field_missing")).doesNotThrowAnyException();
    }

    @Test
    void countsByEntityAndRule() {
        try (MetricCapture capture = new MetricCapture()) {
            DomainRuleMetrics.rejected("history_diagnose", "duplicate_code");
            DomainRuleMetrics.rejected("history_diagnose", "duplicate_code");
            assertThat(capture.sum("emr.domain.rule_rejected", Attributes.of(
                    AttributeKey.stringKey("entity"), "history_diagnose",
                    AttributeKey.stringKey("rule"), "duplicate_code"))).isEqualTo(2);
        }
    }
}
```

Run: `cd apps/api && ./gradlew test --tests 'com.example.bitcomputer.observability.DomainRuleMetricsTest'` → FAIL(심볼 없음)

- [ ] **Step 2: 구현**

```java
package com.example.bitcomputer.observability;

import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.common.Attributes;

/**
 * 앱 검증이 요청을 거절한 횟수. 거절이 늘면 화면·연동 쪽 문제이고, DB 대조 뷰
 * (emr_observability.integrity_checks)의 위반이 늘면 저장 경로가 이 검증을 우회한 것이다.
 * 속성은 고정 목록의 entity·rule 뿐이다. 입력값·식별자는 넣지 않는다.
 */
public final class DomainRuleMetrics {
    private static final AttributeKey<String> ENTITY = AttributeKey.stringKey("entity");
    private static final AttributeKey<String> RULE = AttributeKey.stringKey("rule");

    private DomainRuleMetrics() {}

    public static void rejected(String entity, String rule) {
        GlobalOpenTelemetry.getMeter("bitcomputer.domain")
                .counterBuilder("emr.domain.rule_rejected")
                .setUnit("{request}")
                .setDescription("앱 검증 규칙이 거절한 요청 수")
                .build()
                .add(1, Attributes.of(ENTITY, entity, RULE, rule));
    }
}
```

- [ ] **Step 3: 호출부 연결**

각 파일에 `import com.example.bitcomputer.observability.DomainRuleMetrics;` 를 넣고 `throw` 바로 앞에 한 줄씩:

- `HistoryDiagnoseServiceImpl` `if (alreadyExists) {` 안: `DomainRuleMetrics.rejected("history_diagnose", "duplicate_code");`
- `HistoryDiseaseServiceImpl` `if (alreadyExists) {` 안: `DomainRuleMetrics.rejected("history_disease", "duplicate_code");`
- `WaitingServiceImpl` 두 곳의 `BusinessSpan.failure("WAITING_ALREADY_COMPLETED");` 다음: `DomainRuleMetrics.rejected("waiting", "already_completed");`
- `PatientServiceImpl.validateRequest` 는 필수값 검사 7개가 모두 `throw new ResponseStatusException(HttpStatus.BAD_REQUEST, ...)` 이다. 메서드를 아래처럼 감싸 한 곳에서 센다.

```java
    private void validateRequest(PatientDTO request) {
        try {
            requireFields(request);
        } catch (ResponseStatusException e) {
            DomainRuleMetrics.rejected("patient", "required_field_missing");
            throw e;
        }
    }

    private void requireFields(PatientDTO request) {
        // 기존 validateRequest 본문(요청 null 검사부터 성별 검사까지)을 그대로 옮긴다.
    }
```

`requireFields` 의 본문은 기존 `validateRequest` 본문 7개 if 문을 한 글자도 바꾸지 않고 옮긴다.

- [ ] **Step 4: 테스트**

Run: `cd apps/api && ./gradlew test --init-script ../../.github/ci/exclude-known-failures.init.gradle`
Expected: BUILD SUCCESSFUL

- [ ] **Step 5: 커밋**

```bash
git add apps/api/src/main/java/com/example/bitcomputer/observability/DomainRuleMetrics.java apps/api/src/test/java/com/example/bitcomputer/observability/DomainRuleMetricsTest.java apps/api/src/main/java/com/example/bitcomputer/serviceImpl
git commit -m "feat(observability): 앱 검증 규칙이 거절한 요청 수를 센다"
```

---

### Task 5: 워커 RUNNING 메시지에 redelivered

**Files:**
- Modify: `services/validation-agent/app/rabbit_worker.py:150`
- Modify: `services/prescription/certificate_worker.py:128`
- Test: `services/validation-agent/tests/test_rabbit_worker.py`, `services/prescription/tests/test_certificate_worker.py`

**Interfaces:**
- Produces: RUNNING 메시지 `{"jobId": str, "status": "RUNNING", "redelivered": bool}` (Task 2·3 이 읽는다)

- [ ] **Step 1: 실패하는 테스트**

`services/validation-agent/tests/test_rabbit_worker.py` 끝에:

```python
def test_running_message_carries_redelivered_flag():
    connection, channel = _FakeConnection(), _FakeChannel()
    method = _Method()
    method.redelivered = True

    rabbit_worker.handle_delivery(
        connection, channel, method, _body("job-3"), "result.q", runner=lambda _r: _Result()
    )

    assert channel.published[0] == {"jobId": "job-3", "status": "RUNNING", "redelivered": True}


def test_first_delivery_is_not_redelivered():
    connection, channel = _FakeConnection(), _FakeChannel()

    rabbit_worker.handle_delivery(
        connection, channel, _Method(), _body("job-4"), "result.q", runner=lambda _r: _Result()
    )

    assert channel.published[0]["redelivered"] is False
```

`services/prescription/tests/test_certificate_worker.py` 끝에(파일의 기존 가짜 객체 이름 `_FakeConnection`·`_FakeChannel`·`_Method`·`_body`·`_ok` 를 쓴다. 이름이 다르면 파일에 맞춘다):

```python
def test_running_message_carries_redelivered_flag():
    conn, ch = _FakeConnection(), _FakeChannel()
    method = _Method()
    method.redelivered = True
    cw.handle_delivery(conn, ch, method, _body("j-5"), "result.q", runner=_ok)
    assert ch.published[0] == {"jobId": "j-5", "status": "RUNNING", "redelivered": True}
```

`_Method` 에 `redelivered` 속성이 없으면 `redelivered = False` 를 클래스에 추가한다.

Run: `cd services/validation-agent && LLM_PROVIDER=stub ARANGO_PASSWORD=x python -m pytest -q tests/test_rabbit_worker.py -k redelivered` → FAIL

- [ ] **Step 2: 구현**

두 워커 모두 RUNNING 발행 줄을 교체:

```python
        _publish(channel, result_queue, {
            "jobId": job_id,
            "status": "RUNNING",
            # 브로커가 다시 보낸 요청이면 True. Spring 이 emr.async_job.redelivered 로 센다.
            "redelivered": bool(getattr(method, "redelivered", False)),
        })
```

- [ ] **Step 3: 두 서비스 전체 테스트**

Run:
```bash
cd services/validation-agent && LLM_PROVIDER=stub ARANGO_PASSWORD=x python -m pytest -q
cd ../prescription && LLM_PROVIDER=stub ARANGO_PASSWORD=x python -m pytest -q
```
Expected: 모두 passed. 기존 테스트 중 `channel.published[0] == {"jobId": ..., "status": "RUNNING"}` 처럼 RUNNING 메시지 전체를 비교하던 곳이 있으면 `redelivered` 키를 더해 고친다.

- [ ] **Step 4: 커밋**

```bash
git add services/validation-agent services/prescription
git commit -m "feat(workers): RUNNING 결과에 브로커 재전달 여부를 싣는다"
```

---

### Task 6: 정합성 대조 뷰·쿼리 원문

**Files:**
- Modify: `scripts/observability/create-reader.sql` (1절 뷰 끝, 3절 GRANT)
- Modify: `scripts/observability/validate-queries.sql` (끝에 4번 쿼리)
- Modify: `scripts/observability/README.md` (1절 계약 표·메트릭 표, 2.4 행 수)

**Interfaces:**
- Produces: 뷰 `emr_observability.integrity_checks(check_name VARCHAR, violation_count BIGINT)` 7행 고정. 수집 SQL(글자 그대로 Task 8 이 복사):

```sql
SELECT check_name, violation_count
FROM emr_observability.integrity_checks
ORDER BY check_name
```

- [ ] **Step 1: create-reader.sql 1절 끝(`certificate_job_state` 뷰 다음)에 뷰 추가**

```sql
-- 정합성 대조. 위반 건수만 내보낸다 - 어떤 행이 위반인지(식별자)는 뷰 밖으로 나가지 않는다.
-- 7행 고정. FK 로 이미 막힌 관계(history->patient, history_diagnose->history,
-- waiting->patient)는 검사하지 않는다. 집계가 있어 MERGE 가 아니라 TEMPTABLE 이다.
-- 시각 비교는 벽시계(Asia/Seoul) 컬럼과 UTC_TIMESTAMP() + 9시간으로 한다.
CREATE OR REPLACE ALGORITHM = TEMPTABLE SQL SECURITY DEFINER
VIEW emr_observability.integrity_checks AS
SELECT 'validation_done_without_result' AS check_name, COUNT(*) AS violation_count
FROM bitcomputer.validation_job j
LEFT JOIN bitcomputer.validation_result r ON r.id = j.result_id
WHERE j.status = 'DONE' AND r.id IS NULL
UNION ALL
SELECT 'validation_result_orphan', COUNT(*)
FROM bitcomputer.validation_result r
WHERE r.event_id = 0
  AND NOT EXISTS (SELECT 1 FROM bitcomputer.validation_job j WHERE j.result_id = r.id)
UNION ALL
SELECT 'job_history_missing',
       (SELECT COUNT(*) FROM bitcomputer.validation_job j
        WHERE NOT EXISTS (SELECT 1 FROM bitcomputer.history h WHERE h.id = j.history_id))
     + (SELECT COUNT(*) FROM bitcomputer.certificate_job c
        WHERE c.history_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM bitcomputer.history h WHERE h.id = c.history_id))
UNION ALL
SELECT 'prescription_duplicate_code', COUNT(*)
FROM (SELECT history_id, code FROM bitcomputer.history_diagnose
      GROUP BY history_id, code HAVING COUNT(*) > 1) d
UNION ALL
SELECT 'disease_duplicate_code', COUNT(*)
FROM (SELECT history_id, code FROM bitcomputer.history_disease
      GROUP BY history_id, code HAVING COUNT(*) > 1) d
UNION ALL
SELECT 'validation_stuck', COUNT(*)
FROM bitcomputer.validation_job
WHERE status IN ('PENDING', 'RUNNING')
  AND COALESCE(started_at, created_at) < UTC_TIMESTAMP() + INTERVAL 9 HOUR - INTERVAL 30 MINUTE
UNION ALL
SELECT 'certificate_done_without_text', COUNT(*)
FROM bitcomputer.certificate_job
WHERE status = 'DONE' AND (medical_certificate IS NULL OR TRIM(medical_certificate) = '');
```

- [ ] **Step 2: 3절 GRANT 추가와 확인 문구 수정**

`GRANT SELECT ON emr_observability.certificate_job_state ...` 다음 줄:

```sql
GRANT SELECT ON emr_observability.integrity_checks      TO 'otel_job_reader'@'%';
```

마지막 주석 `-- USAGE 한 줄과 SELECT 두 줄이어야 한다.` → `-- USAGE 한 줄과 SELECT 세 줄이어야 한다.`
1절 위 주석 "수집 계정이 읽을 수 있는 것은 여기 적힌 네 컬럼뿐이다." 다음 줄에 추가: `-- 예외는 integrity_checks 로, 검사 이름과 건수만 준다.`

- [ ] **Step 3: validate-queries.sql 끝에 추가**

머리 주석의 `**세 쿼리 모두 행 수가 고정이다(8, 4, 4).**` → `**쿼리마다 행 수가 고정이다(가용성 1, 8, 4, 4, 정합성 7).**` 로 바꾼다(가용성 쿼리가 파일에 없으면 `(8, 4, 4, 정합성 7)`). 파일 끝:

```sql

-- ---------- 4. emr.integrity.violations ----------
-- 5분마다(수신기 sql_query/integrity). 검사 이름별 위반 건수 7행.
SELECT check_name, violation_count
FROM emr_observability.integrity_checks
ORDER BY check_name;
```

- [ ] **Step 4: README 갱신**

1절 계약 표 `뷰` 행 값에 `, integrity_checks — 컬럼 check_name violation_count` 추가. 메트릭 표에 행 추가:

```markdown
| `emr.integrity.violations` | `violation_count` | `{row}` | 속성 `check`(7개) | 7 |
```

2.3 의 "마지막에 `GRANT USAGE` 한 줄과 `GRANT SELECT` 두 줄" → "세 줄". 2.4 의 "16행이어야 한다(8 + 4 + 4)." → "첫 세 쿼리 16행(8 + 4 + 4), 정합성 쿼리 7행. 정합성 값이 0 이 아니면 곧바로 고치지 말고 건수를 기록해 기준선으로 삼는다."

- [ ] **Step 5: 문법 확인과 커밋**

로컬 MySQL 이 없으면 Task 9 에서 prod 로 확인한다. 여기서는 괄호·세미콜론만 눈으로 확인한다.

```bash
git add scripts/observability
git commit -m "feat(observability): 정합성 대조 뷰와 수집 쿼리를 추가한다"
```

---

### Task 7: emr PR·이미지 빌드·배포

- [ ] **Step 1: push 와 PR**

```bash
git push -u origin feat/job-observability-metrics
gh pr create --repo HappyGladDelightedJoy/bitcomputer-emr --base main --title "feat(observability): 비동기 job 처리시간·재전달·중복과 정합성 계측" --body-file <scratchpad>/emr-pr.md
```

본문: 변경 요약(메트릭 6종, validation 소비자 가드·트랜잭션, 워커 계약 `redelivered`, 정합성 뷰), 배포 뒤 할 일(Task 9 뷰 적용), 테스트 결과. AI 표기 없음.

- [ ] **Step 2: CI 통과 확인** — `ci-gate` 성공, `build-push` 가 `spring-boot`·`validation-agent`·`prescription` 이미지를 올린다.
- [ ] **Step 3: 사용자 승인 뒤 병합**(squash). 병합 뒤 main CI 가 gitops 자동 PR(`automation/emr-prod-images`)을 만든다. 제목이 한국어일 수 있으니 브랜치 이름으로 찾는다:

```bash
gh pr list --repo HappyGladDelightedJoy/bitcomputer-gitops --head automation/emr-prod-images --state open
```

- [ ] **Step 4: 자동 PR 병합(사용자 승인) 뒤 롤아웃 확인** — Argo `Synced/Healthy`, spring-boot·validation-agent·prescription-api·certificate-api 파드가 새 태그.

---

## 2부 — gitops 수집기와 DB

### Task 8: sql_query/integrity 수신기

**Files:**
- Modify: `envs/prod/observability/cluster-values.yaml` (`sql_query:` 블록 끝 다음, pipelines metrics receivers)
- Test: `tests/test_observability.py` (`ClusterContract`)

**Interfaces:**
- Consumes: Task 6 SQL 원문, 뷰 이름 `emr_observability.integrity_checks`

- [ ] **Step 1: 실패하는 테스트**

`ClusterContract` 에 추가:

```python
    def test_integrity_receiver_reads_only_the_integrity_view(self):
        receivers = self.config["cluster"]["receivers"]
        integrity = receivers["sql_query/integrity"]
        base = receivers["sql_query"]
        # 접속은 기존 읽기 계정 그대로. 주기만 5분이다.
        for key in ("driver", "host", "port", "database", "username", "password", "additional_params"):
            self.assertEqual(integrity[key], base[key], key)
        self.assertEqual(integrity["collection_interval"], "300s")
        self.assertEqual(integrity["max_open_conn"], 1)
        [query] = integrity["queries"]
        self.assertEqual(query["sql"].strip(),
                         "SELECT check_name, violation_count\nFROM emr_observability.integrity_checks\nORDER BY check_name")
        [metric] = query["metrics"]
        self.assertEqual(metric["metric_name"], "emr.integrity.violations")
        self.assertEqual(metric["value_column"], "violation_count")
        self.assertEqual(metric["attribute_columns"], ["check_name"])
        self.assertEqual(metric["data_type"], "gauge")
        self.assertIn("sql_query/integrity", self.config["cluster"]["service"]["pipelines"]["metrics"]["receivers"])
```

Run: `python3 -m unittest tests.test_observability -v` → FAIL(KeyError 'sql_query/integrity')

- [ ] **Step 2: 설정 추가**

`cluster-values.yaml` 의 `sql_query:` 수신기 블록 끝(`emr.async_job.finished_5m` 메트릭 정의 다음, `processors:` 위)과 같은 들여쓰기로:

```yaml
    # 정합성 대조(emr scripts/observability/create-reader.sql 의 integrity_checks 뷰). 위반 건수만 온다.
    # 테이블 전체를 훑는 집계라 5분마다. SQL 은 validate-queries.sql 4번과 글자까지 같다.
    sql_query/integrity:
      driver: mysql
      host: ${env:OTEL_DB_HOST}
      port: 3306
      database: emr_observability
      username: ${env:OTEL_DB_USERNAME}
      password: ${env:OTEL_DB_PASSWORD}
      additional_params:
        tls: "true"
        timeout: 5s
        readTimeout: 15s
      collection_interval: 300s
      timeout: 30s
      max_open_conn: 1
      queries:
        - sql: |
            SELECT check_name, violation_count
            FROM emr_observability.integrity_checks
            ORDER BY check_name
          metrics:
            - metric_name: emr.integrity.violations
              value_column: violation_count
              attribute_columns: [check_name]
              data_type: gauge
              value_type: int
              unit: "{row}"
```

`additional_params` 는 기존 `sql_query` 와 같아야 한다(테스트가 비교). 기존 블록 값이 위와 다르면 기존 값을 복사한다.

pipelines:

```yaml
        receivers: [k8s_cluster, prometheus, sql_query, sql_query/integrity, http_check/internal_availability]
```

속성 이름이 `check_name` 이므로 Datadog 태그도 `check_name` 이다(스펙의 `check` 대신). 이후 대시보드·모니터는 `check_name` 을 쓴다.

- [ ] **Step 3: 기존 테스트 보정**

`test_sql_reads_only_the_reader_views` 는 `receivers["sql_query"]` 만 보므로 그대로 통과해야 한다. `test_db_credentials_and_ca_come_from_platform_resources` 의 `used` 계산도 `sql_query` 만 본다. 새 수신기의 env 도 같은 세 키인지 확인하도록 그 테스트에 한 줄 추가:

```python
        used_integrity = set(re.findall(r"\$\{env:([A-Z_]+)\}", yaml.safe_dump(self.config["cluster"]["receivers"]["sql_query/integrity"])))
        self.assertEqual(used_integrity, keys)
```

Run: `python3 -m unittest discover -s tests -p 'test_*.py' -v` → 전부 OK. `helm lint`·`helm template` 은 gitops CI(`chart.yml`)가 돈다.

- [ ] **Step 4: 커밋**(PR 은 Task 9 로 뷰가 생긴 뒤 연다. 뷰 없이 수집기가 먼저 뜨면 권한 오류 로그만 난다.)

```bash
git add envs/prod/observability/cluster-values.yaml tests/test_observability.py
git commit -m "feat(observability): 정합성 대조 뷰를 5분마다 수집한다"
```

---

### Task 9: prod RDS 에 뷰 적용 (메인 세션, 서브에이전트 아님)

- [ ] **Step 1:** emr README 2.2 대로 bastion 포트포워딩(127.0.0.1:13306). bastion id·RDS 주소는 `aws ec2 describe-instances`·`aws rds describe-db-instances` 로 찾는다.
- [ ] **Step 2:** README 2.3 명령으로 `create-reader.sql` 실행(Task 6 브랜치의 파일). 비밀번호는 파이프로만 넘기고 화면에 찍지 않는다. 기대: `SHOW GRANTS` 에 USAGE 1줄 + SELECT 3줄.
- [ ] **Step 3:** 2.4 명령으로 `validate-queries.sql` 실행. 기대: 마지막 결과 7행, NULL 없음. 값을 기록한다(기준선).
- [ ] **Step 4:** 거부 확인 두 가지(README 2.4)가 여전히 실패하는지.
- [ ] **Step 5:** gitops 브랜치 push, PR 생성, CI 통과, 사용자 승인 병합. 병합 뒤 `otel-cluster` 파드 재시작 없이 설정 반영되는지(Argo sync 로 ConfigMap 해시가 바뀌면 재시작됨) 확인하고, 10분 안에 Datadog `emr.integrity.violations` 7개 `check_name` 이 오는지 `get_datadog_metric` 으로 확인.

---

## 3부 — infra SNS 권한

### Task 10: Datadog 통합 역할에 SNS 발행 권한

**Files:**
- Create: `modules/60-observability/12-datadog-notify.tf`
- Test: `environments/prod/tests/observability.tftest.hcl`

- [ ] **Step 1: 워크트리**

```bash
cd C:/Users/kjbdd/Projects/EMR/bitcomputer-infra && git fetch -q && git worktree add -b feat/datadog-sns-notify ../.worktrees/infra-dd-sns origin/main
```

- [ ] **Step 2: 실패하는 테스트** — `observability.tftest.hcl` 에서 Datadog 통합 역할이 켜지는 기존 run(변수 `datadog_external_id` 를 주는 run)을 찾아, 같은 변수로 새 run 을 추가한다:

```hcl
run "datadog_can_publish_only_to_the_primary_alarm_topic" {
  command = plan
  module { source = "../../modules/60-observability" }
  variables {
    # 통합 역할이 켜지는 기존 run 의 variables 를 그대로 복사한다.
  }
  assert {
    condition = (
      length(aws_iam_role_policy.datadog_notify) == 1 &&
      strcontains(aws_iam_role_policy.datadog_notify[0].policy, "sns:Publish") &&
      !strcontains(aws_iam_role_policy.datadog_notify[0].policy, "\"Resource\":\"*\",\"Sid\":\"PublishAlarms\"")
    )
    error_message = "Datadog must publish only to the primary observability alarm topic."
  }
}
```

`variables` 블록은 주석 대신 기존 run 의 값을 실제로 복사해 채운다. `flags_off_create_and_read_nothing` 의 assert 에 `length(aws_iam_role_policy.datadog_notify) == 0 &&` 를 추가한다.

Run: `terraform -chdir=environments/prod test -filter=tests/observability.tftest.hcl` → FAIL(리소스 없음)

- [ ] **Step 3: 구현**

```hcl
# Datadog 모니터 알림을 CloudWatch 경보와 같은 SNS 토픽으로 보낸다(@sns-<토픽 이름>).
# 읽기 정책(10-datadog-integration.tf)과 나눠, 쓰기 권한이 어디에 있는지 한눈에 보이게 한다.
# 토픽 목록 조회는 Datadog SNS 통합이 알림 대상 토픽을 찾는 데 쓴다.
resource "aws_iam_role_policy" "datadog_notify" {
  count = local.datadog_integration_enabled ? 1 : 0

  name = "${var.name_prefix}-datadog-integration-notify"
  role = aws_iam_role.datadog_integration[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ListTopics"
        Effect   = "Allow"
        Action   = ["sns:ListTopics"]
        Resource = "*"
      },
      {
        Sid      = "PublishAlarms"
        Effect   = "Allow"
        Action   = ["sns:Publish"]
        Resource = aws_sns_topic.alarms["primary"].arn
      },
    ]
  })
}
```

`aws_sns_topic.alarms` 의 키가 `primary` 가 아니면 `00-data.tf` 의 `delivery_regions` 키에 맞춘다. 통합 역할이 켜져 있는데 파이프라인 플래그가 꺼져 토픽이 없을 수 있으면 `count` 를 `local.datadog_integration_enabled && length(aws_sns_topic.alarms) > 0 ? 1 : 0` 으로 한다.

- [ ] **Step 4:** `terraform fmt -recursive` 와 테스트 통과 확인. README(모듈) 권한 절에 한 줄 추가.
- [ ] **Step 5: 커밋·PR·plan·apply**

```bash
git add modules/60-observability environments/prod/tests/observability.tftest.hcl
git commit -m "feat(observability): Datadog 이 경보 SNS 토픽으로 알림을 보낼 수 있게 한다"
git push -u origin feat/datadog-sns-notify
```

PR → 병합(사용자) → `gh workflow run infra.yml` plan(stage 는 observability 가 속한 stage) → S3 `review.txt` 에서 `aws_iam_role_policy.datadog_notify` 1 add 만 있는지 확인 → apply 요청 → 이슈 2인 승인 대기(우회 금지).
- [ ] **Step 6:** Datadog Amazon SNS 통합 타일에서 토픽 `emr-platform-prod-observability-alarms` 가 보이는지 확인(사용자 UI). 구독(이메일 등)은 기존처럼 손으로 붙어 있는지 확인.

---

## 4부 — Datadog (메인 세션, MCP)

### Task 11: 원본 보관

- [ ] **Step 1:** 6개 대시보드를 `get_datadog_dashboard` 로 읽어 gitops 워크트리 `observability/datadog/original/<slug>.json` 으로 저장(id·url·author·created/modified·tags 제거). slug: `pi8`=`core-flow`, `8d8`=`async-jobs-mq`, `uht`=`data-integrity`, `epw`=`components`, `9dj`=`access-audit`, `ihh`=`k8s-overview`.
- [ ] **Step 2:** README 담당 표에 6개를 추가(원래 작성자는 팀원, 옵저버빌리티 적용은 이번 작업).
- [ ] **Step 3:** 커밋 `docs(observability): 팀 대시보드 6개 원본 정의를 보관한다`.

### Task 12: 퍼센타일 켜기와 새 메트릭 도착 확인

- [ ] **Step 1:** Task 7 롤아웃 뒤 검증 job 1건, 진단서 job 1건을 화면에서 만든다(사용자) 또는 기존 트래픽을 기다린다.
- [ ] **Step 2:** `search_datadog_metrics` 로 `emr.async_job.duration`, `emr.async_job.publish` 존재 확인. `get_datadog_metric_context` 로 태그 `job_type`·`outcome`·`phase` 확인.
- [ ] **Step 3:** 사용자에게 Metrics Summary 에서 `emr.async_job.duration` 의 percentiles 를 켜 달라고 요청. 켠 뒤 `p95:emr.async_job.duration{env:prod,phase:total} by {job_type}` 가 값을 내는지 확인.

### Task 13: 모니터 생성

모든 모니터 공통:
- 이름 앞에 `[EMR prod]`, 태그 `env:prod`, `service:emr`, `dashboard:<slug>`.
- 메시지 끝에 알림 대상 `@sns-emr-platform-prod-observability-alarms`(Task 10 완료 전에는 빼고 만든 뒤 Task 10 뒤 `update_datadog_monitor` 로 추가). `access-audit` 모니터에는 넣지 않는다(CloudWatch 경보가 이미 보냄).
- 메시지에 "어디서 보나": 해당 대시보드 URL과 드릴다운 검색어.
- 임계값은 만들기 전에 `recommend_monitor_threshold` 로 최근 7일을 확인하고, 아래 초안보다 더 합리적이면 그 값을 쓴다.

| slug | 이름 | 쿼리 | 초안 임계 |
|---|---|---|---|
| async-jobs-mq | 비동기 job 전체시간 p95 | `percentile(last_15m):p95:emr.async_job.duration{env:prod,phase:total} by {job_type} > 300` | warn 120 |
| async-jobs-mq | 비동기 job 실패 | `sum(last_15m):sum:emr.async_job.duration.count{env:prod,phase:total,outcome:failed} by {job_type}.as_count() > 3` (count 이름은 Task 12 에서 확인한 distribution 이면 `count:emr.async_job.duration{...}` 형식) | warn 1 |
| async-jobs-mq | 브로커 재전달 발생 | `sum(last_30m):sum:emr.async_job.redelivered{env:prod} by {job_type}.as_count() > 0` | — |
| async-jobs-mq | 버려진 결과(중복·모르는 job) | `sum(last_30m):sum:emr.async_job.result_ignored{env:prod} by {job_type,reason}.as_count() > 0` | — |
| async-jobs-mq | 발행 실패 | `sum(last_10m):sum:emr.async_job.publish{env:prod,outcome:failed} by {job_type}.as_count() > 0` | — |
| async-jobs-mq | pending 최고령 | `max(last_10m):max:emr.async_job.oldest_age{env:prod,job_status:pending} by {job_type} > 600` | warn 300, no-data 알림 20분 |
| async-jobs-mq | MQ 소비자 없음 | `max(last_10m):max:aws.amazonmq.consumer_count{broker:emr-platform-prod-mq} < 1` | no-data 알림 30분 |
| data-integrity | 정합성 위반 | `max(last_15m):max:emr.integrity.violations{env:prod} by {check_name} > 0` | Task 9 기준선이 0 이 아니면 `check_name` 별 기준선 초과로 |
| data-integrity | 정합성 수집 끊김 | 위 모니터의 `notify_no_data: true`, `no_data_timeframe: 20` | — |
| data-integrity | DB 쿼리 오류율 | `sum(last_10m):sum:trace.mysql.query.errors{env:prod,service:spring-boot}.as_count() / sum:trace.mysql.query.hits{env:prod,service:spring-boot}.as_count() > 0.01` | warn 0.005 |
| data-integrity | 커넥션 대기 | `avg(last_10m):max:db.client.connections.pending_requests{env:prod,service:spring-boot} > 5` | warn 1 |
| data-integrity | RDS CPU | `avg(last_15m):max:aws.rds.cpuutilization{dbinstanceidentifier:emr-platform-prod-rds} > 85` | warn 70 |
| data-integrity | DB 읽기 가용성 | `max(last_10m):max:emr.availability.mysql.read_success{env:prod}` no-data 10분 | — |
| core-flow | API 5xx 비율 | `sum(last_10m):sum:trace.http.server.request.errors{env:prod,service:spring-boot,resource_name:*/api/*}.as_count() / sum:trace.http.server.request.hits{env:prod,service:spring-boot,resource_name:*/api/*}.as_count() > 0.05` | warn 0.02 |
| core-flow | API p95 지연 | `percentile(last_10m):p95:trace.http.server.request{env:prod,service:spring-boot,resource_name:*/api/*} > 2` | warn 1 |
| core-flow | ALB unhealthy 대상 | `max(last_5m):max:aws.applicationelb.un_healthy_host_count{aws_account:987622176301} by {targetgroup} > 0` | — |
| core-flow | CloudFront 5xx | `avg(last_10m):avg:aws.cloudfront.5xx_error_rate{aws_account:987622176301} > 5` | warn 1 |
| components | Deployment 가용 부족 | `max(last_10m):max:k8s.deployment.desired{env:prod} by {kube_deployment} - max:k8s.deployment.available{env:prod} by {kube_deployment} > 0` | — |
| k8s-overview | Pending 파드 지속 | `min(last_10m):sum:karpenter_pods_state{phase:pending} > 0` | — |
| k8s-overview | 컨테이너 재시작 급증 | `sum(last_15m):monotonic_diff(sum:k8s.container.restarts{env:prod} by {kube_deployment}) > 3` | — |
| k8s-overview | NotReady 노드 | `max(last_5m):sum:k8s.node.condition_ready{env:prod,condition:false} > 0` (지표 이름은 만들기 전 `search_datadog_metrics` 로 확인) | — |
| access-audit | AccessDenied·Forbidden·보안 변경 | CloudWatch 경보와 같은 조건 3개를 `emr.logs.*` 로. 알림 대상 없음 | — |

- [ ] **Step 1:** 쿼리마다 `validate_monitor_definition` → `create_datadog_monitor`. 실패하면 오류 원문을 보고 지표 이름·태그를 `get_datadog_metric_context` 로 고쳐 다시.
- [ ] **Step 2:** 만든 모니터 id 목록을 slug 별로 기록(Task 14 의 상태 위젯과 README 에 씀).

### Task 14: 대시보드 6개 보강

공통(스펙 O1~O5):
- 맨 위 줄: 노트("이 화면으로 답하는 질문", "이상하면 다음으로 갈 곳" 링크) + `manage_status` 위젯(`query: "tag:dashboard:<slug>"`, `summary_type: monitors`) + "배포" 막대 시계열 `sum:emr.deploy.count{*}.as_count()`(Task 시작 전에 `get_datadog_metric_context` 로 태그를 확인해 `env:prod` 로 좁힐 수 있으면 좁힌다).
- `{*}` 를 쓰는 모든 쿼리를 prod 태그로 바꾼다. test 환경 쿼리(`mysql.*`, `test_svc.*`)는 지운다.
- 앱 신호 위젯 `custom_links`:
  - 트레이스: `{"label": "트레이스 보기", "link": "/apm/traces?query=env%3Aprod%20service%3Aspring-boot%20resource_name%3A{{resource_name.value}}"}`
  - 로그: `{"label": "로그 보기", "link": "/logs?query=env%3Aprod%20service%3Aspring-boot%20{{resource_name.value}}"}`
  - 파드: `{"label": "파드 보기", "link": "/orchestration/explorer/pod?query=kube_deployment%3A{{kube_deployment.value}}"}`
  - 템플릿 변수는 위젯이 group by 하는 태그만 쓴다.
- 위젯마다 `validate_dashboard_widget` 로 확인 뒤 `upsert_datadog_dashboard`. `reflow_type: fixed` 대시보드는 x/y 를 유지한다.

대시보드별:

- [ ] **8d8 async-jobs-mq**: 중복 쿼리(공백만 다른 `finished_5m` 넷) 정리. 새 묶음 "처리시간": `p50/p95/p99:emr.async_job.duration{env:prod,phase:total} by {job_type}` 시계열, `phase` 별 p95 막대(queue_wait·run). 새 묶음 "재시도·중복": `sum:emr.async_job.redelivered{env:prod} by {job_type}.as_count()`, `sum:emr.async_job.result_ignored{env:prod} by {job_type,reason}.as_count()`, `sum:emr.async_job.publish{env:prod} by {job_type,outcome}.as_count()`. 트레이스 링크는 `operation_name:rabbitmq.process` 로.
- [ ] **uht data-integrity**: 설명 교체(SQS·Firehose 문구 삭제, "앱 레벨 관측 없음" 삭제). `mysql.*` 전부와 `test_svc.integrity.total_recent` 삭제. 새 묶음 "정합성 대조": `max:emr.integrity.violations{env:prod} by {check_name}` 표(query_table, 0 초과 빨강) + 시계열. "앱 규칙 거절": `sum:emr.domain.rule_rejected{env:prod} by {entity,rule}.as_count()`. "쿼리": `sum:trace.mysql.query.hits{env:prod,service:spring-boot,resource_name:insert_*}.as_count()`(select_·update_·delete_ 각각), `p95`/`p99:trace.mysql.query{env:prod,service:spring-boot} by {resource_name}` top list 10, `sum:trace.mysql.query.errors{...} by {resource_name}` top list. "커넥션 풀": `db.client.connections.usage`·`pending_requests`·`wait_time`. RDS 는 `dbinstanceidentifier:emr-platform-prod-rds` 로 좁힌다.
- [ ] **pi8 core-flow**: 흐름 단계 노트/링크에 다음 대시보드(`async-jobs-mq`, `data-integrity`, `k8s-overview`) 링크. 상태 위젯. 드릴다운.
- [ ] **epw components**: 상태 위젯, 드릴다운, `{*}`·No Data 규칙 점검.
- [ ] **9dj access-audit**: 상태 위젯, 위젯별 로그 검색 링크(`/logs?query=source%3Acloudtrail%20...`), 설명에 "알림은 CloudWatch 경보가 SNS 로 보낸다".
- [ ] **ihh k8s-overview**: 상태 위젯, 배포 막대, 파드·노드 드릴다운. 설명의 "EKS 가용성·확장 대시보드" 참조는 삭제된 대시보드이므로 gitops 보관본 경로로 바꾼다.

### Task 15: 태그 제거와 JSON 보관

- [ ] **Step 1:** 사용자에게 모니터 20여 개와 대시보드 6개의 `ai:created_with_ai` 태그 제거를 요청하고, 끝나면 `search_datadog_monitors`·`get_datadog_dashboard` 로 태그가 없는지 확인.
- [ ] **Step 2:** 대시보드 6개를 `observability/datadog/<slug>.json`(id·tags 제거), 모니터를 `observability/datadog/monitors/<slug>.json`(id·created·modified·overall_state·tags 의 `ai:*` 제거) 으로 저장. README 에 복원 방법과 모니터 목록.
- [ ] **Step 3:** 설계·계획 문서와 함께 gitops PR. 병합은 사용자.
- [ ] **Step 4:** 메모리 `observability-implementation-kickoff.md` 갱신(새 메트릭, 대시보드·모니터 상태, 남은 일).

---

## 실행 순서와 병렬성

- Task 1 → 2 → 3 → 4 는 같은 파일군이라 순서대로. Task 5·6 은 1 과 병렬 가능(다른 디렉터리).
- Task 8 은 6 과 병렬, Task 10 은 언제든 병렬.
- Task 9 는 6 뒤, Task 12 는 7 뒤, Task 13·14 는 12·9 뒤, Task 15 는 13·14·사용자 태그 제거 뒤.
- 1부(Task 1~6)는 서브에이전트(sonnet), 7·9·10 의 apply·11~15 는 메인 세션.
