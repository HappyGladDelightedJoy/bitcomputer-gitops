#!/usr/bin/env python3
"""Real Collector -> localhost Datadog intake; synthetic records only.

Tests automatic exporterhelper retries, its persisted queue after process restart,
and decoded wire payload privacy. This is not a Datadog backend/UI acceptance test.
"""
import argparse
import copy
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yaml
import zstandard

ROOT = Path(__file__).resolve().parents[1]
SCOPE = "github.com/open-telemetry/opentelemetry-collector-contrib/receiver/k8sobjectsreceiver"
SECRET = "SYNTHETIC-NOT-A-REAL-SECRET-DO-NOT-EXPORT"
CLUSTER_UID = "11111111-2222-4333-8444-555555555555"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def attributes(values):
    return [{"key": k, "value": {"stringValue": v}} for k, v in values.items()]


def records(uid, route="orchestrator", scope=SCOPE):
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {
        "name": uid, "uid": uid, "namespace": "validation", "resourceVersion": "12",
        "annotations": {"private": SECRET}}, "spec": {"nodeName": "validation-node",
        "containers": [{"name": "app", "image": "example.invalid/test:v1",
                        "env": [{"name": "DB_PASSWORD", "value": SECRET}], "args": [SECRET]}]},
        "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}}
    return {"resourceLogs": [{"resource": {"attributes": attributes({
        "k8s.cluster.name": "validation-only", "k8s.cluster.uid": CLUSTER_UID,
        "emr.telemetry.route": route, "private": SECRET})}, "scopeLogs": [{
            "scope": {"name": scope}, "logRecords": [{"timeUnixNano": str(time.time_ns()),
                "body": {"stringValue": json.dumps(pod)}}]}]}]}


def wait_for(predicate, timeout, message):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.1)
    raise AssertionError(message)


def decoded(payload):
    # Datadog agent-payload has a binary envelope before its Zstd protobuf frame.
    offset = payload.find(b"\x28\xb5\x2f\xfd")
    assert offset >= 0, "Expected real Datadog Zstd protobuf payload"
    with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(payload[offset:])) as reader:
        return reader.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    args = parser.parse_args()
    binary = str(Path(args.binary).resolve())
    captured = []
    mode = {"fail": False, "fail_first": True}

    class Intake(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            status = 503 if mode["fail"] or mode["fail_first"] else 202
            mode["fail_first"] = False
            captured.append({"path": self.path, "body": body, "status": status,
                             "cluster": self.headers.get("X-Dd-Orchestrator-ClusterID")})
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b"{}")

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"valid":true}')

        def log_message(self, *args):
            pass

    intake = ThreadingHTTPServer(("127.0.0.1", 0), Intake)
    threading.Thread(target=intake.serve_forever, daemon=True).start()
    process = None
    output = None
    try:
        with tempfile.TemporaryDirectory(prefix="emr-object-runtime-") as temporary:
            folder = Path(temporary)
            queue = folder / "queue"
            queue.mkdir()
            config = copy.deepcopy(yaml.safe_load((ROOT / "envs/prod/observability/orchestrator/gateway-values.yaml").read_text(encoding="utf8"))["alternateConfig"])
            port = free_port()
            url = f"http://127.0.0.1:{intake.server_port}"
            config["receivers"]["otlp"]["protocols"] = {"http": {"endpoint": f"127.0.0.1:{port}"}}
            config["extensions"]["health_check"]["endpoint"] = f"127.0.0.1:{free_port()}"
            config["extensions"]["file_storage"]["directory"] = str(queue)
            exporter = config["exporters"]["datadog/objects"]
            exporter["api"] = {"site": "datadog.invalid", "key": "1" * 32, "fail_on_invalid_key": False}
            exporter["orchestrator_explorer"]["endpoint"] = url + "/orchestrator"
            exporter["retry_on_failure"].update({"initial_interval": "200ms", "max_interval": "300ms"})
            for signal in ("logs", "metrics", "traces"):
                exporter.setdefault(signal, {})["endpoint"] = url + "/" + signal
            config["service"]["telemetry"] = {"logs": {"level": "info"}, "metrics": {"level": "none"}}
            config_path = folder / "collector.yaml"
            config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf8")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("DD_", "AWS_", "OTEL_"))}
            env.update({"NO_PROXY": "127.0.0.1,localhost", "HTTP_PROXY": "http://127.0.0.1:1",
                        "HTTPS_PROXY": "http://127.0.0.1:1"})
            log_path = folder / "collector.log"
            output = log_path.open("w", encoding="utf8")

            def ready():
                if process.poll() is not None:
                    raise AssertionError(log_path.read_text(encoding="utf8")[-6000:])
                try:
                    with socket.create_connection(("127.0.0.1", port), .1):
                        return True
                except OSError:
                    return False

            def start():
                return subprocess.Popen([binary, "--config", str(config_path)], env=env, stdout=output, stderr=output)

            def send(batch):
                request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/logs",
                    json.dumps(batch).encode(), {"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=10) as response:
                    assert response.status == 200

            process = start()
            wait_for(ready, 20, "Collector did not start")
            send(records("automatic-retry-pod"))
            wait_for(lambda: any(c["status"] == 202 for c in captured), 15,
                     "No successful automatic retry after 503")
            assert len(captured) >= 2 and captured[0]["status"] == 503
            for packet in captured:
                assert packet["path"] == "/orchestrator", "Object leaked into ordinary intake"
                content = decoded(packet["body"])
                assert SECRET.encode() not in content, "Secret retained in wire payload"
                assert b"automatic-retry-pod" in content and b"validation-node" in content
                assert packet["cluster"] == CLUSTER_UID
            print("PASS automatic 503 -> retry -> 202, decoded wire privacy and Node/cluster identity")

            # Non-object traffic must not reach either ordinary or object Datadog intakes.
            prior = len(captured)
            send(records("not-an-object-route", route="ordinary", scope="application"))
            time.sleep(1)
            assert len(captured) == prior, "Unexpected forwarding of unrelated traffic"
            print("PASS unrelated telemetry filtered out")

            mode["fail"] = True
            send(records("persisted-queue-pod"))
            wait_for(lambda: any(b"persisted-queue-pod" in decoded(c["body"]) for c in captured[prior:]),
                     10, "Second batch was not attempted")
            process.terminate()
            process.wait(timeout=15)
            mark = len(captured)
            mode["fail"] = False
            process = start()
            wait_for(ready, 20, "Collector did not restart")
            wait_for(lambda: any(c["status"] == 202 and b"persisted-queue-pod" in decoded(c["body"])
                                for c in captured[mark:]), 15, "Persisted queue did not recover without resubmission")
            print("PASS persisted queue retries after process restart without new input")
            process.terminate()
            process.wait(timeout=15)
            process = None
            output.close()
            output = None
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if output is not None:
            output.close()
        intake.shutdown()
        intake.server_close()


if __name__ == "__main__":
    main()
