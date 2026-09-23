"""관측 스택(OTel Collector) 계약 테스트. AWS·쿠버네티스 접근이 필요 없다.

upstream opentelemetry-collector 차트를 envs/prod/observability/*-values.yaml 로 렌더해
Collector 설정이 다른 곳과 맞물린 이름(Service 주소·포트·시크릿·ConfigMap·컴포넌트 이름)을
지키는지 본다. 차트는 OTEL_COLLECTOR_CHART(압축을 푼 디렉터리나 .tgz)가 있으면 그것을,
없으면 Application 의 targetRevision 으로 ghcr.io 에서 받는다 - 미러(ECR)는 CI 가 읽을 수 없다.

OTELCOL_VALIDATE=1 이면 렌더된 설정을 contrib 이미지의 `validate` 로 한 번 더 검사한다
(docker 필요. 이미지 태그는 values 의 image.tag 를 따른다).
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
HELM = os.environ.get("HELM_BINARY", "helm")
DOCKER = os.environ.get("DOCKER_BINARY", "docker")
COMPONENTS = ("gateway", "node", "cluster")
UPSTREAM_CHART = "oci://ghcr.io/open-telemetry/opentelemetry-helm-charts/opentelemetry-collector"
UPSTREAM_IMAGE = "ghcr.io/open-telemetry/opentelemetry-collector-releases/opentelemetry-collector-contrib"
MIRROR_IMAGE = "642323425230.dkr.ecr.ap-northeast-2.amazonaws.com/emr/mirror/otel-collector-contrib"
GATEWAY_ENDPOINT = "otel-gateway.observability.svc.cluster.local:4317"

# contrib 0.160.0 에서 이름이 바뀐 컴포넌트. 옛 이름은 경고와 함께 아직 동작하지만 쓰지 않는다.
DEPRECATED = {
    "receivers": {"filelog", "kubeletstats", "k8sobjects", "sqlquery"},
    "processors": {"k8sattributes", "resourcedetection", "cumulativetodelta"},
    "exporters": {"otlp", "otlphttp"},
}

_workdir = None
_chart = None


def setUpModule():
    global _workdir, _chart
    _workdir = Path(tempfile.mkdtemp(prefix="otel-test-"))
    local = os.environ.get("OTEL_COLLECTOR_CHART")
    if local:
        _chart = local
        return
    version = chart_source(application("platform-otel-gateway"))["targetRevision"]
    run([HELM, "pull", UPSTREAM_CHART, "--version", str(version), "--destination", str(_workdir)])
    _chart = str(next(_workdir.glob("opentelemetry-collector-*.tgz")))


def tearDownModule():
    shutil.rmtree(_workdir, ignore_errors=True)


def run(command, **kwargs):
    try:
        return subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", check=True, **kwargs)
    except subprocess.CalledProcessError as exc:
        raise AssertionError(f"{command[0]} 실패 (exit {exc.returncode}): {' '.join(command)}\n"
                             f"{exc.stdout}\n{exc.stderr}") from exc


def load(relative):
    return yaml.safe_load((ROOT / relative).read_text(encoding="utf-8"))


def application(stem):
    """argocd/ 로 올라간 뒤에도, argocd/staged/ 에 있는 동안에도 같은 테스트가 돈다."""
    for directory in ("argocd", "argocd/staged"):
        path = ROOT / directory / f"{stem}.yaml"
        if path.is_file():
            return yaml.safe_load(path.read_text(encoding="utf-8"))
    raise AssertionError(f"{stem}.yaml 이 argocd/ 에도 argocd/staged/ 에도 없다")


def chart_source(app):
    return next(s for s in app["spec"]["sources"] if s.get("chart") == "opentelemetry-collector")


def render(component):
    result = run([HELM, "template", f"otel-{component}", _chart, "-n", "observability",
                  "-f", f"envs/prod/observability/{component}-values.yaml"])
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def resource(docs, kind, name):
    return next(doc for doc in docs if doc["kind"] == kind and doc["metadata"]["name"] == name)


def relay(docs):
    config_map = next(doc for doc in docs if doc["kind"] == "ConfigMap")
    return yaml.safe_load(config_map["data"]["relay"])


def container(workload):
    return workload["spec"]["template"]["spec"]["containers"][0]


class _Rendered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = {component: render(component) for component in COMPONENTS}
        cls.config = {component: relay(docs) for component, docs in cls.docs.items()}


class VersionsAgree(unittest.TestCase):
    """Collector 셋이 한 차트 버전·한 이미지 태그를 쓴다. 미러는 이 둘만 올린다."""

    def test_applications_share_chart_version(self):
        versions = {chart_source(application(f"platform-otel-{c}"))["targetRevision"] for c in COMPONENTS}
        self.assertEqual(len(versions), 1, versions)

    def test_values_share_mirrored_image(self):
        images = {(load(f"envs/prod/observability/{c}-values.yaml")["image"]["repository"],
                   load(f"envs/prod/observability/{c}-values.yaml")["image"]["tag"]) for c in COMPONENTS}
        self.assertEqual(len(images), 1, images)
        repository, tag = images.pop()
        self.assertEqual(repository, MIRROR_IMAGE)
        self.assertRegex(tag, r"^\d+\.\d+\.\d+$")

    def test_git_sources_use_the_root_repository(self):
        # 재구축 때 connection-id 가 argocd/ 에서만 바뀌고 staged/ 에 옛 값이 남으면 켜는 순간 깨진다.
        root = load("argocd/root-app.yaml")["spec"]["source"]["repoURL"]
        stems = ["platform-observability-resources"] + [f"platform-otel-{c}" for c in COMPONENTS]
        for stem in stems:
            spec = application(stem)["spec"]
            for source in spec.get("sources", [spec.get("source")]):
                if not source.get("chart"):
                    self.assertEqual(source["repoURL"], root, stem)


class StagedApplicationsStayOff(unittest.TestCase):
    """argocd/staged/ 는 root 가 읽지 않는 자리다. 그 전제가 깨지면 병합이 곧 배포다."""

    def test_root_does_not_recurse(self):
        source = load("argocd/root-app.yaml")["spec"]["source"]
        self.assertFalse((source.get("directory") or {}).get("recurse", False))

    def test_staged_file_is_not_also_live(self):
        staged = ROOT / "argocd" / "staged"
        for path in staged.glob("*.yaml"):
            self.assertFalse((ROOT / "argocd" / path.name).exists(), path.name)


class GatewayContract(_Rendered):
    def test_service_is_the_address_node_and_cluster_send_to(self):
        service = resource(self.docs["gateway"], "Service", "otel-gateway")
        ports = {p["name"]: p["port"] for p in service["spec"]["ports"]}
        self.assertEqual(ports, {"otlp": 4317, "metrics": 8888})
        for component in ("node", "cluster"):
            exporters = {name: e for name, e in self.config[component]["exporters"].items()
                         if name.split("/")[0] == "otlp_grpc"}
            self.assertIn("otlp_grpc/gateway", exporters, component)
            for name, exporter in exporters.items():
                self.assertEqual(exporter["endpoint"], GATEWAY_ENDPOINT, f"{component}/{name}")

    def test_two_replicas_on_system_nodes_with_budget(self):
        deployment = resource(self.docs["gateway"], "Deployment", "otel-gateway")
        self.assertEqual(deployment["spec"]["replicas"], 2)
        self.assertEqual(deployment["spec"]["template"]["spec"]["nodeSelector"], {"workload": "system"})
        self.assertTrue(deployment["spec"]["template"]["spec"]["topologySpreadConstraints"])
        budget = resource(self.docs["gateway"], "PodDisruptionBudget", "otel-gateway")
        self.assertEqual(budget["spec"]["minAvailable"], 1)

    def test_api_key_comes_from_external_secret(self):
        env = {e["name"]: e for e in container(resource(self.docs["gateway"], "Deployment", "otel-gateway"))["env"]}
        ref = env["DD_API_KEY"]["valueFrom"]["secretKeyRef"]
        external = load("platform/observability/externalsecret-datadog.yaml")
        self.assertEqual(ref["name"], external["spec"]["target"]["name"])
        self.assertIn(ref["key"], [d["secretKey"] for d in external["spec"]["data"]])
        self.assertEqual(self.config["gateway"]["exporters"]["datadog"]["api"]["key"], "${env:DD_API_KEY}")

    def test_datadog_endpoints_match_privatelink_names(self):
        exporter = self.config["gateway"]["exporters"]["datadog"]
        self.assertEqual(exporter["api"]["site"], "ap1.datadoghq.com")
        self.assertEqual(exporter["metrics"]["endpoint"], "https://api.ap1.datadoghq.com")
        self.assertEqual(exporter["traces"]["endpoint"], "https://trace.agent.ap1.datadoghq.com")
        self.assertEqual(exporter["logs"]["endpoint"], "https://http-intake.logs.ap1.datadoghq.com")

    def test_only_gateway_holds_datadog(self):
        for component in ("node", "cluster"):
            self.assertNotIn("datadog", self.config[component].get("exporters", {}))
            env = container(next(d for d in self.docs[component] if d["kind"] in ("DaemonSet", "Deployment")))["env"]
            self.assertNotIn("DD_API_KEY", [e["name"] for e in env])

    def test_traces_are_redacted_before_the_connector(self):
        # 원시 경로·쿼리(환자 id·이름)와 예외 메시지·스택이 Datadog 으로 나가지 않는다.
        cfg = self.config["gateway"]
        self.assertEqual(cfg["service"]["pipelines"]["traces"]["processors"], ["memory_limiter", "transform/redact"])
        text = yaml.safe_dump(cfg["processors"]["transform/redact"])
        for key in ("url.query", "url.full", "url.path", "http.url", "http.target", "db.statement", "db.query.text",
                    "exception.message", "exception.stacktrace"):
            with self.subTest(key=key):
                self.assertIn(f'"{key}"', text)
        # Redis 명령 문장에는 토큰 블랙리스트 키("blacklist:<JWT>")가 실린다. 옛·새 semconv 둘 다 지운다.
        span = next(s for s in cfg["processors"]["transform/redact"]["trace_statements"] if s["context"] == "span")
        self.assertIn('delete_key(attributes, "db.statement") where attributes["db.system"] == "redis"',
                      span["statements"])
        self.assertIn('delete_key(attributes, "db.query.text") where attributes["db.system.name"] == "redis"',
                      span["statements"])

    def test_logs_batches_stay_under_gateway_receive_limit(self):
        # 한도를 넘은 메시지는 ResourceExhausted 로 거절되고 보내는 쪽은 재시도 없이 배치를 버린다.
        grpc = self.config["gateway"]["receivers"]["otlp"]["protocols"]["grpc"]
        self.assertGreaterEqual(grpc.get("max_recv_msg_size_mib", 0), 32)
        limit = grpc["max_recv_msg_size_mib"] * 1024 * 1024
        # 로그 한 건의 최악 크기: container 가 합친 줄(max_log_size)이 body 와 json_parser 가 푼
        # attributes 로 두 번 실리고, 파일 경로 같은 속성이 조금 붙는다. cluster 의 k8s_objects 도
        # 같은 기준으로 본다.
        operators = self.config["node"]["receivers"]["file_log"]["operators"]
        max_log_size = next(op for op in operators if op["type"] == "container")["max_log_size"]
        per_record = 2 * max_log_size + 4096
        for component in ("node", "cluster"):
            with self.subTest(component=component):
                config = self.config[component]
                batches = [p for p in config["service"]["pipelines"]["logs"]["processors"] if p.split("/")[0] == "batch"]
                self.assertEqual(len(batches), 1, batches)
                cap = config["processors"][batches[0]].get("send_batch_max_size", 0)
                self.assertGreater(cap, 0)   # 0 이면 개수 제한이 없다
                self.assertLessEqual(cap * per_record, limit // 2, f"{batches[0]} send_batch_max_size={cap}")


class NodeContract(_Rendered):
    def test_daemonset_listens_on_host_port_and_tolerates_ai(self):
        daemonset = resource(self.docs["node"], "DaemonSet", "otel-node-agent")
        ports = {p["name"]: p for p in container(daemonset)["ports"]}
        self.assertEqual(ports["otlp"]["hostPort"], 4317)
        self.assertNotIn("otlp-http", ports)
        tolerations = daemonset["spec"]["template"]["spec"]["tolerations"]
        self.assertIn({"key": "workload", "operator": "Equal", "value": "ai", "effect": "NoSchedule"}, tolerations)

    def test_daemonset_can_preempt_on_packed_nodes(self):
        # 앱이 HOST_IP:4317 로 보내므로 노드마다 떠 있어야 한다. 꽉 찬 노드에서도 자리를 얻는다.
        daemonset = resource(self.docs["node"], "DaemonSet", "otel-node-agent")
        self.assertEqual(daemonset["spec"]["template"]["spec"].get("priorityClassName"), "system-node-critical")

    def test_logs_queue_outlasts_retry_window(self):
        # batch/logs 가 64 건씩 자르면 요청 수로 센 큐는 금방 찬다. 큐가 차서 버린 줄은 file_log 로
        # 되돌아가지 않으므로, gateway 가 retry 창만큼 멈춰도 초당 200 줄을 담아야 한다.
        config = self.config["node"]
        pipeline = config["service"]["pipelines"]["logs"]
        self.assertEqual(len(pipeline["exporters"]), 1, pipeline["exporters"])
        exporter = config["exporters"][pipeline["exporters"][0]]
        queue = exporter["sending_queue"]
        self.assertTrue(queue["enabled"])
        batch = next(p for p in pipeline["processors"] if p.split("/")[0] == "batch")
        sizer = queue.get("sizer", "requests")
        self.assertIn(sizer, ("requests", "items"))
        per_request = 1 if sizer == "items" else config["processors"][batch]["send_batch_max_size"]
        capacity = queue["queue_size"] * per_request
        retry_seconds = int(exporter["retry_on_failure"]["max_elapsed_time"].rstrip("s"))
        self.assertGreaterEqual(capacity, 200 * retry_seconds, f"sizer={sizer} queue_size={queue['queue_size']}")

    def test_file_log_excludes_its_own_pods(self):
        exclude = self.config["node"]["receivers"]["file_log"]["exclude"]
        self.assertTrue(any("_otel-node-agent-" in path for path in exclude), exclude)
        self.assertEqual(self.config["node"]["receivers"]["file_log"]["storage"], "file_storage")


class ClusterContract(_Rendered):
    def test_single_replica_recreate(self):
        deployment = resource(self.docs["cluster"], "Deployment", "otel-cluster")
        self.assertEqual(deployment["spec"]["replicas"], 1)
        self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")

    def test_db_credentials_and_ca_come_from_platform_resources(self):
        deployment = resource(self.docs["cluster"], "Deployment", "otel-cluster")
        sql_query_config = self.config["cluster"]["receivers"]["sql_query"]
        # 계정은 시크릿, 비밀이 아닌 호스트는 ConfigMap 에서 온다. 둘을 합친 키가 설정이 쓰는 env 전부다.
        refs = container(deployment)["envFrom"]
        external = load("platform/observability/externalsecret-db.yaml")
        config = load("platform/observability/otel-db.yaml")
        self.assertIn({"secretRef": {"name": external["spec"]["target"]["name"]}}, refs)
        self.assertIn({"configMapRef": {"name": config["metadata"]["name"]}}, refs)
        self.assertNotIn("host", [d["remoteRef"]["property"] for d in external["spec"]["data"]])
        keys = {d["secretKey"] for d in external["spec"]["data"]} | set(config["data"])
        used = set(re.findall(r"\$\{env:([A-Z_]+)\}", yaml.safe_dump(sql_query_config)))
        self.assertEqual(used, keys)   # {OTEL_DB_HOST, OTEL_DB_USERNAME, OTEL_DB_PASSWORD}
        used_integrity = set(re.findall(r"\$\{env:([A-Z_]+)\}", yaml.safe_dump(self.config["cluster"]["receivers"]["sql_query/integrity"])))
        self.assertEqual(used_integrity, keys)
        ca = load("platform/observability/rds-ca.yaml")
        volumes = {v["name"]: v for v in deployment["spec"]["template"]["spec"]["volumes"]}
        self.assertEqual(volumes["rds-ca"]["configMap"]["name"], ca["metadata"]["name"])
        self.assertEqual(sql_query_config["additional_params"]["tls"], "true")

    def test_sql_reads_only_the_reader_views(self):
        # 읽기 계정은 두 뷰의 SELECT 만 가진다(emr scripts/observability/create-reader.sql).
        sql_query_config = self.config["cluster"]["receivers"]["sql_query"]
        allowed = {"emr_observability.validation_job_state", "emr_observability.certificate_job_state"}
        self.assertEqual(sql_query_config["database"], "emr_observability")
        for query in sql_query_config["queries"]:
            # 가용성 확인은 테이블을 읽거나 권한을 넓히지 않는 상수 SELECT 다.
            if query["sql"].strip() == "SELECT 1 AS available":
                continue
            tables = set(re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_]+\.[A-Za-z_]+)", query["sql"], re.IGNORECASE))
            self.assertTrue(tables, query["sql"])
            self.assertLessEqual(tables, allowed, query["sql"])
            self.assertNotIn("bitcomputer.", query["sql"])
        self.assertEqual([m["metric_name"] for q in sql_query_config["queries"] for m in q["metrics"]],
                         ["emr.availability.mysql.read_success", "emr.async_job.count", "emr.async_job.oldest_age", "emr.async_job.finished_5m"])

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


class ComponentNames(_Rendered):
    """렌더된 설정만 보고 잡을 수 있는 것 - otelcol validate 가 없어도 돈다."""

    def test_no_default_or_deprecated_components(self):
        for component, config in self.config.items():
            for section, names in DEPRECATED.items():
                types = {key.split("/")[0] for key in config.get(section, {})}
                self.assertFalse(types & names, f"{component}.{section}: {types & names}")
            self.assertFalse({"jaeger", "zipkin"} & set(config.get("receivers", {})), component)
            self.assertNotIn("debug", config.get("exporters", {}), component)

    def test_pipelines_reference_defined_components(self):
        for component, config in self.config.items():
            defined = {section: set(config.get(section, {})) for section in ("receivers", "processors", "exporters")}
            connectors = set(config.get("connectors", {}))
            for name, pipeline in config["service"]["pipelines"].items():
                self.assertLessEqual(set(pipeline["receivers"]), defined["receivers"] | connectors, f"{component}/{name}")
                self.assertLessEqual(set(pipeline.get("processors", [])), defined["processors"], f"{component}/{name}")
                self.assertLessEqual(set(pipeline["exporters"]), defined["exporters"] | connectors, f"{component}/{name}")
            self.assertIn("health_check", config["service"]["extensions"], component)

    def test_images_are_mirrored_and_pinned(self):
        for component, docs in self.docs.items():
            for doc in docs:
                if doc["kind"] in ("DaemonSet", "Deployment"):
                    image = container(doc)["image"]
                    self.assertTrue(image.startswith(MIRROR_IMAGE + ":"), image)
                    self.assertFalse(image.endswith(":latest"), image)


@unittest.skipUnless(os.environ.get("OTELCOL_VALIDATE") == "1", "OTELCOL_VALIDATE=1 일 때만 (docker 필요)")
class OtelcolValidate(_Rendered):
    """contrib 이미지가 실제로 설정을 받아들이는지. 컴포넌트 이름·필드 오타를 여기서 잡는다."""

    def test_validate(self):
        tag = load("envs/prod/observability/gateway-values.yaml")["image"]["tag"]
        # kubelet_stats 는 serviceAccount 인증 파일을 만들 때 읽는다. 내용은 검사하지 않으므로
        # 공개 인증서(RDS CA)와 아무 토큰으로 채운다.
        account = _workdir / "serviceaccount"
        account.mkdir(exist_ok=True)
        (account / "ca.crt").write_text(load("platform/observability/rds-ca.yaml")["data"]["ap-northeast-2-bundle.pem"],
                                        encoding="utf-8")
        (account / "token").write_text("validate", encoding="utf-8")
        env = {"DD_API_KEY": "validate", "MY_POD_IP": "127.0.0.1", "OTEL_K8S_NODE_IP": "127.0.0.1",
               "OTEL_K8S_NODE_NAME": "validate", "OTEL_DB_HOST": "db.invalid",
               "OTEL_DB_USERNAME": "validate", "OTEL_DB_PASSWORD": "validate"}
        for component, docs in self.docs.items():
            with self.subTest(component=component):
                folder = _workdir / component
                folder.mkdir(exist_ok=True)
                config_map = next(doc for doc in docs if doc["kind"] == "ConfigMap")
                (folder / "relay.yaml").write_text(config_map["data"]["relay"], encoding="utf-8")
                # datadog 수출기는 만들 때 호스트 이름을 찾는다. 클라우드 메타데이터가 없는 곳에서는
                # 컨테이너 hostname 으로 떨어지므로 알아볼 수 있는 이름을 준다.
                command = [DOCKER, "run", "--rm", "--hostname", "otelcol-validate"]
                for key, value in env.items():
                    command += ["-e", f"{key}={value}"]
                # node 의 file_storage 는 만들 때 디렉터리가 있는지 본다. 파드는 hostPath
                # (DirectoryOrCreate)로 받으므로 여기서는 같은 경로에 빈 tmpfs 를 둔다.
                command += ["--tmpfs", "/var/lib/otelcol",
                            "-v", f"{folder}:/conf:ro",
                            "-v", f"{account}:/var/run/secrets/kubernetes.io/serviceaccount:ro",
                            f"{UPSTREAM_IMAGE}:{tag}", "validate", "--config=/conf/relay.yaml"]
                run(command, env={**os.environ, "MSYS_NO_PATHCONV": "1"})


if __name__ == "__main__":
    unittest.main()
