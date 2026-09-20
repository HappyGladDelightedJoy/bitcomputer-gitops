"""Bounded dependency checks; no patient data, business messages or public egress."""
import concurrent.futures
import json
import os
import pathlib
import socket
import ssl
import subprocess
import sys
import time
import uuid

CHECKS = {
    'redis': ('redis', 'redis-ping'),
    'mq': ('mq', 'mq-tls-auth-channel'),
    'images-storage': ('file', 'images-storage-roundtrip'),
    'xray-storage': ('file', 'xray-storage-roundtrip'),
}
ACTIVE = {}


def redis_ping():
    # Matches this deployment's Redis connection. Never query application keys.
    host = os.environ['REDIS_HOST']
    with socket.create_connection((host, int(os.environ.get('REDIS_PORT', '6379'))), timeout=4) as connection:
        if os.environ.get('REDIS_TLS', '').lower() == 'true':
            connection = ssl.create_default_context().wrap_socket(connection, server_hostname=host)
        with connection:
            connection.settimeout(4)
            connection.sendall(b'*1\r\n$4\r\nPING\r\n')
            if connection.makefile('rb').readline(128) != b'+PONG\r\n':
                raise RuntimeError('Redis PING failed')


def mq_connection():
    import pika
    host = os.environ['RABBITMQ_HOST']
    # TLS certificate + hostname verification are always enabled for Amazon MQ.
    params = pika.ConnectionParameters(
        host=host, port=int(os.environ.get('RABBITMQ_PORT', '5671')),
        virtual_host=os.environ.get('RABBITMQ_VHOST', '/'),
        credentials=pika.PlainCredentials(os.environ['RABBITMQ_USERNAME'], os.environ['RABBITMQ_PASSWORD']),
        ssl_options=pika.SSLOptions(ssl.create_default_context(), host),
        socket_timeout=4, stack_timeout=6, blocked_connection_timeout=4,
        connection_attempts=1, heartbeat=10,
    )
    connection = pika.BlockingConnection(params)
    try:
        connection.channel().close()
    finally:
        connection.close()
    # Do not declare queues, publish, consume or acknowledge business messages.


def file_roundtrip(root):
    directory = pathlib.Path(root) / '.emr-observability'
    if directory.is_symlink():
        raise ValueError('Probe directory must not be a symlink')
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / (uuid.uuid4().hex + '.probe')
    payload = b'emr-availability-probe-v1\n'
    created = False
    try:
        with path.open('xb') as output:
            created = True
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        with path.open('rb') as source:
            if source.read(128) != payload:
                raise RuntimeError('Probe readback mismatch')
    finally:
        if created:
            path.unlink()


def run_check(name):
    started = time.monotonic()
    reason = 'check_failed'
    success = 0
    previous = ACTIVE.get(name)
    if previous is not None and previous.poll() is None:
        reason = 'timeout'
    else:
        process = subprocess.Popen([sys.executable, __file__, '--check', name],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ACTIVE[name] = process
        try:
            success = int(process.wait(timeout=8) == 0)
            reason = 'ok' if success else 'check_failed'
        except subprocess.TimeoutExpired:
            process.kill()
            # A blocked NFS syscall may remain uninterruptible. Do not wait or
            # spawn unlimited replacements; retain at most one child per check.
            reason = 'timeout'
    return {'name': name, 'success': success, 'reason': reason,
            'completed_at': time.time(), 'duration_ms': (time.monotonic() - started) * 1000}


def export(results):
    import grpc
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2_grpc import MetricsServiceStub
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
    from opentelemetry.proto.metrics.v1.metrics_pb2 import ResourceMetrics, ScopeMetrics, Metric, Gauge, NumberDataPoint
    from opentelemetry.proto.resource.v1.resource_pb2 import Resource

    def attributes(values):
        return [KeyValue(key=key, value=AnyValue(string_value=str(value))) for key, value in values.items()]

    metrics = []
    for field, suffix, unit in [('success', 'success', '1'), ('completed_at', 'checked_at', 's'), ('duration_ms', 'duration', 'ms')]:
        points = []
        for result in results:
            component, check_id = CHECKS[result['name']]
            points.append(NumberDataPoint(
                attributes=attributes({'component': component, 'check_id': check_id}),
                time_unix_nano=int(result['completed_at'] * 1_000_000_000),
                as_double=float(result[field]),
            ))
        metrics.append(Metric(name='emr.availability.dependency.' + suffix, unit=unit,
                              gauge=Gauge(data_points=points)))
    request = ExportMetricsServiceRequest(resource_metrics=[ResourceMetrics(
        resource=Resource(attributes=attributes({
            'service.name': 'emr-availability', 'deployment.environment.name': 'prod',
            'env': 'prod', 'k8s.cluster.name': 'emr-platform-prod', 'k8s.namespace.name': 'bitcomputer',
        })), scope_metrics=[ScopeMetrics(metrics=metrics)])])
    with grpc.insecure_channel(os.environ.get('OTEL_ENDPOINT', 'otel-gateway.observability.svc.cluster.local:4317')) as channel:
        response = MetricsServiceStub(channel).Export(request, timeout=5)
        if response.partial_success.rejected_data_points:
            raise RuntimeError('OTLP rejected points')


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--check':
        name = sys.argv[2]
        if name == 'redis':
            redis_ping()
        elif name == 'mq':
            mq_connection()
        elif name in CHECKS:
            file_roundtrip('/checks/' + name)
        else:
            raise ValueError('Unknown check')
        return
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        while True:
            started = time.monotonic()
            results = list(pool.map(run_check, CHECKS))
            delivered = False
            try:
                export(results)
                delivered = True
            except Exception:
                # Never log exception messages containing hosts or credentials.
                pass
            print(json.dumps({'event': 'dependency_availability', 'exported': delivered,
                              'checks': results}), flush=True)
            if '--once' in sys.argv:
                if not delivered:
                    raise RuntimeError('OTLP export failed')
                return
            time.sleep(max(1, 30 - (time.monotonic() - started)))


if __name__ == '__main__':
    main()
