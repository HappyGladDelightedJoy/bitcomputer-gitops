# Redis / MQ / EFS availability evidence

`observability-resources` includes `platform/observability/dependency-probe.yaml`.
It adds one independent Deployment in `bitcomputer`; app and Collector manifests
are unchanged. The current app's ECR validation-agent image supplies Python,
pika and OTLP gRPC libraries. The command is overridden and no worker starts.

Every 30 seconds, four bounded subprocesses perform:

| check_id | What success proves | What it does not prove |
| --- | --- | --- |
| redis-ping | Configured Redis endpoint responds PONG | Cache correctness or business-key access |
| mq-tls-auth-channel | TLS certificate/hostname verification, application authentication, channel open/close | Publishing, consuming or completing a business job |
| images-storage-roundtrip | Isolated file write, fsync, readback and deletion on images-storage PVC | Every application's permissions, patient-file correctness |
| xray-storage-roundtrip | Same check on xray-storage PVC | Every file's correctness or browser download path |

Only `.emr-observability/<random UUID>.probe` files containing a fixed 26-byte
non-patient marker are touched. Files are exclusively created and only the
created file is deleted. A forced process termination can leave its tiny marker;
there is no recursive deletion or cleanup of other files.

The Pod runs as UID/GID 1000, mounts no service-account token, uses a read-only
container root filesystem and drops all capabilities. It references only the
required ConfigMap keys and the existing ESO-managed RabbitMQ password. No
new IAM grant, public endpoint, ECR repository or internet egress is required.
Redis currently has no password/TLS in the app configuration; update the probe
connection settings together with any future Redis authentication/TLS change.

Metrics go to the existing `otel-gateway.observability.svc.cluster.local:4317`
and through its Datadog exporter/PrivateLink path:

- `emr.availability.dependency.success`: 1 success, 0 explicit check failure.
- `emr.availability.dependency.checked_at`: actual completion Unix timestamp.
- `emr.availability.dependency.duration`: total subprocess elapsed milliseconds,
  including Python startup; it is not an application/Redis command latency.

Tags include env, cluster, component and a bounded check_id. No credentials,
hosts, exception messages, business identifiers or patient content are emitted.
Failure detail in the probe's structured log is bounded to `check_failed` or
`timeout`. OTLP delivery failure is recorded separately as `exported: false`.

Each check has an 8-second timeout. A process stuck in an uninterruptible NFS
call is retained until exit rather than spawning unlimited replacements. Pod
CPU request is 100m and limit is 1 core: a 200m total limit was insufficient for
four concurrent Python startups and produced probe-induced timeouts in testing.

Dashboard integration is maintained in the existing App Builder app and existing
Redis/MQ/EFS tabs. The flow requires all configured checks to pass within 150
seconds; both PVC checks are required for the EFS card. Explicit fresh failure
is red; stale/missing results remain unknown. Current operational metric warnings
can still show yellow even when a connection probe passes. No data is filled with
zero and an old success is not revived by a new query/rollup timestamp.

Regenerate after code changes:

```powershell
python scripts/render_dependency_probe.py
python -m unittest discover -s tests -p test_dependency_probe.py
```

The generated ConfigMap is verified against the script by the regression test.
Its code hash changes the Pod template for rollouts. Both PVCs and the existing
application ConfigMap/Secret must exist; missing dependencies leave the probe
Pending and its previous results expire instead of remaining green.

Roll back by reverting this additive manifest in GitOps. No app or Collector
restart is required. Keep the dashboard's unknown state if check data stops.
