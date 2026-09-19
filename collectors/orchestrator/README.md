# Isolated object Collector

Version: `0.160.0-hostmap.1`. This is a maintained patch distribution, not an
unmodified OpenTelemetry Contrib image. Only the staged object gateway uses it.
No metrics/traces/general application log deployment should use this image.

## Build and tests

Requires Linux, Python 3, and Go 1.26.8 (official linux-amd64 archive SHA256
`d0f743b33e8d8945e6b1f432edd15785c70507121d6e2a723b21285eddf8b57b`).

```sh
bash collectors/orchestrator/build.sh test
bash collectors/orchestrator/build.sh build
collectors/orchestrator/.build/dist/otelcol-orchestrator --version
docker build -t otelcol-orchestrator:0.160.0-hostmap.1 collectors/orchestrator
```

`BUILD_DIR` optionally places generated artifacts in another directory. OCB and
all selected components are pinned to 0.160.0; stable config providers are 1.66.0.
The Datadog module is downloaded through Go's checksum database and checked
against its fixed module sum. Two original source files additionally require
exact SHA256 hashes. A mismatched upstream file fails the build. Only the small
logsagentexporter module is copied; no Datadog repository is vendored.
The runtime image uses a digest-pinned distroless base with CA roots and UID 65532.

`manifest_boundary_test.go` runs inside the patched upstream package. A real
localhost HTTP receiver decodes Datadog's actual zstd/protobuf message, verifies
the minimized manifest and cluster/Pod/Node identifiers, responds 503 then 202,
and verifies an identical batch reaches HTTP again. These tests call the export
function again explicitly; the root runtime harness tests automatic exporter
retry from OTLP. OTLP acceptance alone does not count as Datadog delivery.

Local regression evidence (2026-09-19, WSL Ubuntu 24.04): the stock v0.82.0
module failed the HTTP test with sensitive content in the decoded payload,
`503 must propagate to retry caller`, and `attempts=1`. The patched module
passed all six Hostmap tests and eight subcases under Go 1.26.8, including
actual wire payloads containing watch Pod/init/ephemeral and Deployment inputs.
To reproduce the failing stock boundary without replacing the working build,
use `PATCH_MODE=baseline BUILD_DIR=/tmp/hostmap-baseline bash
collectors/orchestrator/build.sh test`. This intentionally exits nonzero.

## Privacy contract

Before translation, logs are copied and each object is projected through a
recursive field allowlist. Supported kinds are Pod, Node, Namespace,
Deployment, ReplicaSet, DaemonSet, StatefulSet, and autoscaling/v2 HPA.
UID, name, resourceVersion, owner references, selected service/topology labels,
Pod node/IP/phase/Ready/restart/resource fields, Node provider/capacity/identity,
workload replica state, and HPA target/current/desired replica counts remain.
Pull objects and watch ADDED/MODIFIED/DELETED wrappers are supported. Workload
Pod templates, init containers, and ephemeral containers use the same projection.

Environment, envFrom, arguments, commands, volume definitions, all annotations,
arbitrary labels/OTLP attributes, and free-form status messages/reasons are removed.
Secret, ConfigMap, unknown kind/API, invalid JSON, and missing identifiers are
rejected with a permanent error containing no input content. Valid siblings are
still sent. HTTP failure takes precedence over permanent rejection so valid
siblings remain retryable. Unexpected instrumentation scopes cannot fall through
to ordinary log export when orchestrator mode is enabled. Allowed field values
(for example names and image names) remain visible; do not put secrets in them.
Explorer raw YAML details intentionally contain less information.

## Delivery contract

The upstream exporter returns HTTP errors to its caller. A fresh manifest cache
is created on each attempt because the upstream translator populates its cache
before HTTP delivery succeeds. Within-attempt UID/version dedup remains; there
is no cross-batch dedup. A retry after a partially delivered multi-chunk batch
may resend already accepted chunks. Delivery is at least once, not exactly once.
Queue durability and exhaustion depend on the deployment's exporterhelper
configuration and storage; this patch does not make an emptyDir survive Pod
replacement. This code does not prove actual Datadog Host Map association.
