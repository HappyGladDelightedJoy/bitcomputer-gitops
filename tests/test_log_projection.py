"""실제 Collector로 EMR 로그의 외부 전송 계약을 확인한다. AWS/Datadog 호출은 없다.

CI: OTELCOL_VALIDATE=1 (기존 chart.yml의 Docker 사용).
로컬: OTELCOL_BINARY=/path/to/otelcol-contrib (values와 같은 버전).
file_log가 CRI/JSON을 파싱한 뒤의 OTLP 레코드를 넣어, 운영 log pipeline의
transform processor를 그대로 실행하고 file exporter 결과를 검사한다.
"""
import copy
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.request
import uuid

import yaml


ROOT = Path(__file__).resolve().parents[1]
RAW = "SYNTHETIC-RAW-PATIENT-DO-NOT-EXPORT"
TRACE = "1234567890abcdef1234567890abcdef"
SPAN = "1234567890abcdef"


def attributes(values):
    def value(item):
        if isinstance(item, bool):
            return {"boolValue": item}
        if isinstance(item, int):
            return {"intValue": str(item)}
        if isinstance(item, float):
            return {"doubleValue": item}
        if isinstance(item, dict):
            return {"kvlistValue": {"values": attributes(item)}}
        return {"stringValue": item}
    return [{"key": key, "value": value(item)} for key, item in values.items()]


def fixture(namespace, fields, body=RAW, container="spring-boot"):
    resource = {"service.name": "spring-boot", "k8s.container.name": container}
    if namespace is not None:
        resource["k8s.namespace.name"] = namespace
    return {
        "resource": {"attributes": attributes(resource)},
        "scopeLogs": [{"logRecords": [{
            "timeUnixNano": str(time.time_ns()),
            "severityNumber": 17,
            "severityText": "ERROR",
            "body": {"stringValue": body},
            "attributes": attributes(fields),
            "traceId": TRACE,
            "spanId": SPAN,
        }]}],
    }


def records(path):
    result = []
    if not path.exists():
        return result
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            batch = json.loads(line)
        except json.JSONDecodeError:
            continue  # exporter가 쓰는 중인 마지막 줄은 다음 조회에서 읽는다.
        for group in batch.get("resourceLogs", []):
            for scope in group.get("scopeLogs", []):
                result.extend(scope.get("logRecords", []))
    return result


@unittest.skipUnless(os.environ.get("OTELCOL_BINARY") or os.environ.get("OTELCOL_VALIDATE") == "1",
                     "OTELCOL_BINARY 또는 OTELCOL_VALIDATE=1 필요")
class LogProjection(unittest.TestCase):
    def test_node_export_keeps_diagnostics_without_raw_emr_content(self):
        node = yaml.safe_load((ROOT / "envs/prod/observability/node-values.yaml").read_text(encoding="utf-8"))
        production = node["alternateConfig"]
        # 필터를 제거해도 테스트가 실행돼 실제 원문 누출로 실패해야 한다.
        names = [name for name in production["service"]["pipelines"]["logs"]["processors"]
                 if name.split("/")[0] == "transform"]
        inputs = [
            fixture("bitcomputer", {"logger_name": "emr.audit", "event_type": "audit",
                    "action": "PATIENT_VIEW", "outcome": "DENIED", "reason_code": "ROLE_NOT_PERMITTED",
                    "actor_role": "NURSE", "correlation_id": "13bd541c-307f-436b-90ba-95cb280d7d1c",
                    "job_id": "32443676-5a17-4a42-9a4f-559ceba972d3",
                    "patient_id": RAW, "message": RAW, "stack_trace": RAW}),
            fixture("bitcomputer", {"logger": "llm-gateway", "provider": "bedrock-converse",
                    "model": "apac.amazon.nova-pro-v1:0", "caller": "certificate-api",
                    "outcome": "failed", "attempts": 2, "upstreamStatus": 429,
                    "inputTokens": 42, "outputTokens": 11, "latencyMs": 480.5,
                    "estimatedCostUsd": 0.001, "failureDetail": RAW, "message": RAW,
                    "diagnostic": {"schema": "emr.diagnostic.v1", "code": "UPSTREAM_RATE_LIMITED",
                        "provider_code": "ThrottlingException", "stage": "upstream", "dependency": "llm"}},
                    container="llm-gateway"),
            fixture("bitcomputer", {"logger_name": "application", "error.type": "IOException",
                    "action": RAW, "job_id": RAW, "outcome": RAW, "message": RAW}),
            fixture("bitcomputer", {}, RAW + "\nSELECT * FROM patient\nexception: " + RAW),
            fixture("bitcomputer", {"logger_name": "application.sql", "message": RAW, "stack_trace": RAW,
                    "diagnostic": {"schema": "emr.diagnostic.v1", "code": "DB_CONSTRAINT",
                        "sql_state": "23000", "sql_error_code": 1062, "stage": "save", "dependency": "rds",
                        "error_type": "java.sql.SQLException", "code_file": "Repository.java", "code_line": 42,
                        "stack": "java.sql.SQLException\n\tat com.example.Repository.save(Repository.java:42)\n",
                        "exception_message": RAW, "request_body": RAW}}),
            fixture("bitcomputer", {"logger": "certificate_api.rabbit", "diagnostic": {
                    "schema": "emr.diagnostic.v1", "code": "JOB_FAILED", "stage": "run", "dependency": "mq",
                    "job_id": "32443676-5a17-4a42-9a4f-559ceba972d3", "attempt": 2, "retry_count": 0,
                    "error_type": "ConnectionError", "code_file": "certificate_worker.py", "code_line": 155,
                    "stack": 'Traceback (most recent call last):\n  File "certificate_worker.py", line 130, in _work\nConnectionError',
                    "exception_message": RAW}}, container="certificate-api"),
            fixture("bitcomputer", {"logger_name": "frontend.exception",
                    "diagnostic": {"schema": "emr.diagnostic.v1", "code": "EXCEPTION", "stack": RAW}},
                    container="frontend"),
            fixture(None, {"message": RAW}),
            fixture("kube-system", {"component": "controller"}, "infrastructure diagnostic"),
            # 거부 경로: 허용 컨테이너인데 code가 등록된 목록에 없는 자유 문자열.
            fixture("bitcomputer", {"logger_name": "application.invalid_code",
                    "diagnostic": {"schema": "emr.diagnostic.v1", "code": RAW}}),
            # 거부 경로: 허용 컨테이너인데 schema가 v1이 아니다.
            fixture("bitcomputer", {"logger_name": "application.schema_v2",
                    "diagnostic": {"schema": "emr.diagnostic.v2", "code": "EXCEPTION", "stack": RAW}}),
            # 거부 경로: diagnostic이 map이 아니라 문자열이다. error_mode: propagate에서도
            # IsMap 가드로 타입 오류 없이 레코드 자체는 계속 내보내져야 한다.
            fixture("bitcomputer", {"logger_name": "application.diagnostic_string", "diagnostic": RAW}),
            # 거부 경로: namespace를 판별하지 못했는데 diagnostic이 붙어 있다.
            fixture(None, {"logger_name": "application.no_namespace",
                    "diagnostic": {"schema": "emr.diagnostic.v1", "code": "EXCEPTION", "stack": RAW}}),
        ]
        with tempfile.TemporaryDirectory(prefix="otel-log-projection-") as directory:
            folder = Path(directory)
            output = folder / "received.json"
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            binary = os.environ.get("OTELCOL_BINARY")
            inside = output.as_posix() if binary else "/test/received.json"
            config = {
                "receivers": {"otlp": {"protocols": {"http": {"endpoint": f"127.0.0.1:{port}"}}}},
                "processors": {name: copy.deepcopy(production["processors"][name]) for name in names},
                "exporters": {"file": {"path": inside, "flush_interval": "100ms"}},
                "service": {"pipelines": {"logs": {
                    "receivers": ["otlp"], "processors": names, "exporters": ["file"]}}},
            }
            path = folder / "config.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            docker = os.environ.get("DOCKER_BINARY", "docker")
            container = "otel-log-test-" + uuid.uuid4().hex
            if binary:
                version = subprocess.run([binary, "--version"], capture_output=True, text=True, check=True)
                self.assertIn(str(node["image"]["tag"]), version.stdout + version.stderr)
                command = [binary, "--config=" + str(path)]
            else:
                image = ("ghcr.io/open-telemetry/opentelemetry-collector-releases/"
                         "opentelemetry-collector-contrib:" + str(node["image"]["tag"]))
                # 최초 이미지 다운로드 시간과 receiver의 준비 시간을 분리한다.
                subprocess.run([docker, "pull", image], capture_output=True, text=True,
                               check=True, timeout=180)
                command = [docker, "run", "--rm", "--name", container, "--user", "0:0",
                           "--network", "host", "-v", f"{folder}:/test", image,
                           "--config=/test/config.yaml"]
            with (folder / "collector.log").open("w", encoding="utf-8") as log:
                process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                           env={**os.environ, "MSYS_NO_PATHCONV": "1"})
                try:
                    deadline = time.monotonic() + 30
                    while True:
                        if process.poll() is not None:
                            self.fail((folder / "collector.log").read_text(encoding="utf-8"))
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                                break
                        except OSError:
                            if time.monotonic() > deadline:
                                self.fail("Collector OTLP receiver did not become ready")
                            time.sleep(0.1)
                    request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/logs",
                        data=json.dumps({"resourceLogs": inputs}).encode(),
                        headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(request, timeout=5) as response:
                        self.assertEqual(response.status, 200)
                        self.assertFalse(json.load(response).get("partialSuccess", {}).get("rejectedLogRecords"))
                    while len(records(output)) < len(inputs) and time.monotonic() < deadline:
                        time.sleep(0.1)
                    actual = records(output)
                    self.assertEqual(len(actual), len(inputs), "로그를 버리는 대신 안전한 레코드를 남겨야 한다")
                    self.assertNotIn(RAW, output.read_text(encoding="utf-8"))
                    fieldsets = [{a["key"]: next(iter(a["value"].values()))
                                  for a in record.get("attributes", [])} for record in actual]
                    audit = next(fields for fields in fieldsets if fields.get("logger_name") == "emr.audit")
                    self.assertEqual(audit["reason_code"], "ROLE_NOT_PERMITTED")
                    self.assertEqual(audit["job_id"], "32443676-5a17-4a42-9a4f-559ceba972d3")
                    llm = next(fields for fields in fieldsets if fields.get("logger") == "llm-gateway")
                    self.assertEqual(str(llm["upstreamStatus"]), "429")
                    self.assertEqual(str(llm["attempts"]), "2")
                    self.assertEqual(llm["latencyMs"], 480.5)
                    llm_detail = {a["key"]: next(iter(a["value"].values())) for a in llm["diagnostic"]["values"]}
                    self.assertEqual(llm_detail["provider_code"], "ThrottlingException")
                    general = next(fields for fields in fieldsets if fields.get("logger_name") == "application")
                    self.assertEqual(general["error.type"], "IOException")
                    self.assertNotIn("action", general)
                    sql = next(fields for fields in fieldsets if fields.get("logger_name") == "application.sql")
                    self.assertEqual(sql["error.kind"], "java.sql.SQLException")
                    self.assertIn("Repository.java:42", sql["error.stack"])
                    self.assertEqual(sql["error.message"], "EMR - DB_CONSTRAINT")
                    # OTLP nested map도 실제 값으로 확인한다.
                    detail = {a["key"]: next(iter(a["value"].values())) for a in sql["diagnostic"]["values"]}
                    self.assertEqual(detail["sql_state"], "23000")
                    self.assertEqual(str(detail["sql_error_code"]), "1062")
                    self.assertEqual(detail["stage"], "save")
                    job = next(fields for fields in fieldsets if fields.get("logger") == "certificate_api.rabbit")
                    detail = {a["key"]: next(iter(a["value"].values())) for a in job["diagnostic"]["values"]}
                    self.assertEqual(str(detail["retry_count"]), "0")
                    self.assertEqual(detail["job_id"], "32443676-5a17-4a42-9a4f-559ceba972d3")
                    for record in actual:
                        self.assertEqual(record["traceId"].lower(), TRACE)
                        self.assertEqual(record["spanId"].lower(), SPAN)
                    self.assertTrue(any(r["body"].get("stringValue") == "infrastructure diagnostic" for r in actual))
                    # 거부 경로: diagnostic·error.* 키가 전혀 없고 본문이 고정 문구로 치환돼야 한다.
                    paired = list(zip(actual, fieldsets))
                    for logger_name in ("frontend.exception", "application.invalid_code",
                                        "application.schema_v2", "application.no_namespace"):
                        record, fields = next((r, f) for r, f in paired if f.get("logger_name") == logger_name)
                        self.assertNotIn("diagnostic", fields, logger_name)
                        self.assertNotIn("error.kind", fields, logger_name)
                        self.assertNotIn("error.stack", fields, logger_name)
                        self.assertNotIn("error.message", fields, logger_name)
                        self.assertEqual(record["body"]["stringValue"], "EMR log - structured fields only", logger_name)
                        self.assertTrue(fields["observability.body_redacted"], logger_name)
                    # 거부 경로: diagnostic이 문자열이라 IsMap 가드로 걸러지지만, error_mode: propagate에서도
                    # 타입 오류 없이 레코드 자체는 사라지지 않고 계속 내보내져야 한다.
                    string_record, string_fields = next(
                        (r, f) for r, f in paired if f.get("logger_name") == "application.diagnostic_string")
                    self.assertNotIn("diagnostic", string_fields)
                    self.assertNotIn("error.kind", string_fields)
                    self.assertNotIn("error.stack", string_fields)
                    self.assertNotIn("error.message", string_fields)
                    self.assertEqual(string_record["body"]["stringValue"], "EMR log - structured fields only")
                    self.assertTrue(string_fields["observability.body_redacted"])
                finally:
                    if not binary:
                        subprocess.run([docker, "rm", "-f", container], capture_output=True, timeout=15)
                    process.terminate()
                    process.wait(timeout=15)


if __name__ == "__main__":
    unittest.main()
