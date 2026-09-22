"""렌더된 차트의 계약 테스트. AWS·쿠버네티스 접근이 필요 없다.

seed-xray Job 이 xraygraph Deployment 와 같은 모델 로더(initContainers)·
스토리지(volumes/volumeMounts) 를 쓰는지, 그리고 그 값이나 seed 결과를 바꾸는
ConfigMap 키가 바뀌면 Job 이름이 바뀌어 새 Job 이 만들어지는지를 본다
(charts/bitcomputer/templates/seed-jobs.yaml 참고).

observability 스위치가 계측 대상 앱 컨테이너 env 에만 OTel 변수를 정해진 순서로
넣는지, 끄면 모든 Deployment 컨테이너 env 가 values 의 apps.<name>.env 그대로인지도
본다(charts/bitcomputer/templates/_observability.tpl 참고). origin/main 렌더와의 바이트
비교는 여기서 하지 않는다.
"""
import copy
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
HELM = os.environ.get("HELM_BINARY", "helm")


def render(*overrides):
    try:
        result = subprocess.run(
            [HELM, "template", "bitcomputer", "charts/bitcomputer", "-n", "bitcomputer",
             "-f", "envs/prod/values.yaml", *overrides],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True,
        )
    except subprocess.CalledProcessError as exc:
        # check=True 만으로 실패하면 helm 이 왜 죽었는지(템플릿 문법 오류 등)가
        # unittest 출력에 안 보인다 - stderr 를 메시지에 그대로 넣는다.
        raise AssertionError(
            f"helm template 실패 (exit {exc.returncode}), overrides={overrides!r}:\n{exc.stderr}"
        ) from exc
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def resource(docs, kind, prefix):
    return next(doc for doc in docs if doc["kind"] == kind
                and doc["metadata"]["name"].startswith(prefix))


def render_seed(*overrides):
    # Seed behavior is tested explicitly even when prod restores existing data.
    return render("--set", "seed.xray.enabled=true", *overrides)


class SeedXraySpecMatchesRuntime(unittest.TestCase):
    """seed-xray Job 이 xraygraph Deployment 와 같은 모델 로더·스토리지를 쓴다."""

    @classmethod
    def setUpClass(cls):
        cls.prod = render_seed()

    def test_seed_job_has_squid_loader_init_container(self):
        runtime = resource(self.prod, "Deployment", "xraygraph")["spec"]["template"]["spec"]
        seed = resource(self.prod, "Job", "seed-xray-")["spec"]["template"]["spec"]
        init_containers = seed.get("initContainers") or []
        self.assertTrue(init_containers, "seed-xray Job 에 initContainers 가 없다")
        names = [c["name"] for c in init_containers]
        self.assertIn("squid-loader", names)
        # xraygraph Deployment 가 붙이는 initContainers 와 완전히 같아야 한다 -
        # 값이 apps.xraygraph.initContainers 한 곳에서만 나온다는 뜻이다.
        self.assertEqual(init_containers, runtime["initContainers"])

    def test_seed_job_mounts_same_storage_and_weights_as_runtime(self):
        runtime = resource(self.prod, "Deployment", "xraygraph")["spec"]["template"]["spec"]
        seed = resource(self.prod, "Job", "seed-xray-")["spec"]["template"]["spec"]

        seed_mounts = {m["mountPath"]: m["name"]
                       for m in seed["containers"][0].get("volumeMounts", [])}
        runtime_mounts = {m["mountPath"]: m["name"]
                          for m in runtime["containers"][0].get("volumeMounts", [])}
        self.assertIn("/app/storage", seed_mounts)
        self.assertIn("/app/weights", seed_mounts)
        self.assertEqual(seed_mounts, runtime_mounts)

        seed_volumes = {v["name"]: v for v in seed["volumes"]}
        runtime_volumes = {v["name"]: v for v in runtime["volumes"]}
        self.assertEqual(
            seed_volumes[seed_mounts["/app/storage"]]["persistentVolumeClaim"]["claimName"],
            "xray-storage",
        )
        self.assertIn("emptyDir", seed_volumes[seed_mounts["/app/weights"]])
        self.assertEqual(seed_volumes, runtime_volumes)


class SeedXrayJobNameHash(unittest.TestCase):
    """initContainers·volumes·seed 결과를 바꾸는 ConfigMap 키가 Job 이름 해시에 들어간다."""

    @classmethod
    def setUpClass(cls):
        cls.prod = render_seed()

    def _seed_job_name(self, docs):
        return resource(docs, "Job", "seed-xray-")["metadata"]["name"]

    def test_same_values_keep_seed_job_name(self):
        repeated = render_seed()
        self.assertEqual(self._seed_job_name(self.prod), self._seed_job_name(repeated))

    def test_init_container_image_change_creates_new_seed_job(self):
        # squid-loader 는 flask-radiology 이미지를 그대로 쓴다 - 그 태그가 바뀌면
        # initContainers 값 자체가 바뀐다.
        changed = render_seed("--set-string", "apps.flask-radiology.image.tag=sha-review")
        before_name = self._seed_job_name(self.prod)
        after = resource(changed, "Job", "seed-xray-")
        self.assertNotEqual(before_name, after["metadata"]["name"])
        loader = after["spec"]["template"]["spec"]["initContainers"][0]
        self.assertTrue(loader["image"].endswith(":sha-review"))

    def test_relevant_config_key_change_creates_new_seed_job(self):
        # USE_TORCH_ANOMALY 는 mock/real anomaly 를 가르는 토글이다 - 이 값이
        # 바뀌면 seed 가 만드는 코퍼스 자체가 달라지므로 Job 이 다시 돌아야 한다.
        changed = render_seed("--set-string", "config.USE_TORCH_ANOMALY=false")
        self.assertNotEqual(self._seed_job_name(self.prod), self._seed_job_name(changed))

    def test_unrelated_config_key_change_keeps_seed_job_name(self):
        # LLM_BEDROCK_MODEL 은 xray seed 와 무관하다 - 바뀌어도 Job 을 다시
        # 돌릴 이유가 없으므로 이름이 그대로여야 한다(불필요한 재적재 방지).
        changed = render_seed("--set-string", "config.LLM_BEDROCK_MODEL=review-model")
        self.assertEqual(self._seed_job_name(self.prod), self._seed_job_name(changed))

    def test_volume_change_creates_new_seed_job(self):
        # --set 은 리스트를 통째로 바꾸므로(항목별 병합이 안 된다) values.yaml 을
        # 그대로 읽어 claim 하나만 바꾼 뒤 override 파일로 넘긴다 - name·mountPath
        # 같은 나머지 필드가 사라지지 않게 하기 위해서다.
        values = yaml.safe_load((ROOT / "charts/bitcomputer/values.yaml").read_text(encoding="utf-8"))
        volumes = values["apps"]["xraygraph"]["volumes"]
        volumes[0]["claim"] = "review-storage"
        with tempfile.TemporaryDirectory() as directory:
            override = Path(directory) / "volumes.yaml"
            override.write_text(
                yaml.safe_dump({"apps": {"xraygraph": {"volumes": volumes}}}), encoding="utf-8"
            )
            changed = render_seed("-f", str(override))
        before = resource(self.prod, "Job", "seed-xray-")
        after = resource(changed, "Job", "seed-xray-")
        self.assertNotEqual(before["metadata"]["name"], after["metadata"]["name"])
        pod = after["spec"]["template"]["spec"]
        after_volumes = {v["name"]: v for v in pod["volumes"]}
        self.assertEqual({v["name"] for v in pod["volumes"]}, {"storage", "weights"})
        self.assertEqual(after_volumes["storage"]["persistentVolumeClaim"]["claimName"], "review-storage")

    def test_seed_job_name_stays_within_63_chars(self):
        for docs in (self.prod, render_seed("--set-string", "apps.flask-radiology.image.tag=sha-review")):
            name = self._seed_job_name(docs)
            self.assertLessEqual(len(name), 63, name)

    def test_long_image_tag_does_not_truncate_away_the_hash(self):
        # 태그를 자르지 않고 그대로 이어 붙이면 63자 제한(trunc 63)이 뒤에 오는
        # 해시까지 통째로 잘라내, 해시가 바뀌어도 이름이 그대로인 상태가 될 수
        # 있다 - 태그를 먼저 잘라 해시가 항상 이름 끝에 남게 한다.
        long_tag = "sha-" + "a" * 80
        changed = render_seed("--set-string", f"apps.xraygraph.image.tag={long_tag}")
        name = self._seed_job_name(changed)
        self.assertLessEqual(len(name), 63, name)
        self.assertRegex(name, r"-[0-9a-f]{8}$", name)


class ProdSeedModes(unittest.TestCase):
    def test_fresh_prod_has_initial_seed_jobs_and_storage(self):
        values = yaml.safe_load((ROOT / "envs/prod/values.yaml").read_text(encoding="utf-8"))
        self.assertIs(values["seed"]["data"]["enabled"], True)
        self.assertIs(values["seed"]["xray"]["enabled"], True)
        docs = render()
        seed_jobs = [d["metadata"]["name"] for d in docs if d["kind"] == "Job"
                     and d["metadata"]["name"].startswith(("seed-data-", "seed-xray-"))]
        self.assertEqual(len(seed_jobs), 2)
        self.assertTrue(resource(docs, "Job", "seed-data-"))
        self.assertTrue(resource(docs, "Job", "seed-xray-"))
        claims = {d["metadata"]["name"] for d in docs if d["kind"] == "PersistentVolumeClaim"}
        self.assertTrue({"arango-data", "images-storage", "xray-storage"} <= claims)

    def test_restored_prod_can_disable_seed_without_removing_storage(self):
        docs = render("--set", "seed.data.enabled=false", "--set", "seed.xray.enabled=false")
        seed_jobs = [d for d in docs if d["kind"] == "Job"
                     and d["metadata"]["name"].startswith(("seed-data-", "seed-xray-"))]
        self.assertEqual(seed_jobs, [])
        claims = {d["metadata"]["name"] for d in docs if d["kind"] == "PersistentVolumeClaim"}
        self.assertTrue({"arango-data", "images-storage", "xray-storage"} <= claims)

    def test_failback_fence_removes_workloads_and_seed_but_keeps_storage(self):
        docs = render("--set", "failback.targetReady=false")
        self.assertFalse(any(d["kind"] == "Deployment" for d in docs))
        self.assertFalse(any(d["kind"] == "Service" for d in docs))
        self.assertFalse(any(d["kind"] == "Job" and d["metadata"]["name"].startswith(("seed-data-", "seed-xray-"))
                             for d in docs))
        claims = {d["metadata"]["name"] for d in docs if d["kind"] == "PersistentVolumeClaim"}
        self.assertTrue({"arango-data", "images-storage", "xray-storage"} <= claims)

    def test_prod_prevents_schema_mutation_during_failback(self):
        values = yaml.safe_load((ROOT / "envs/prod/values.yaml").read_text(encoding="utf-8"))
        self.assertEqual(values["config"]["SPRING_JPA_HIBERNATE_DDL_AUTO"], "validate")
        self.assertEqual(values["config"]["SPRING_SQL_INIT_MODE"], "never")

    def test_fixed_failback_access_points_bind_images_and_certificates(self):
        docs = render("--set-string", "storage.efs.fileSystemId=fs-0123456789abcdef0",
                      "--set-string", "storage.efs.accessPoints.images=fsap-images",
                      "--set-string", "storage.efs.accessPoints.certificates=fsap-certificates")
        images = resource(docs, "PersistentVolume", "bitcomputer-images")
        certs = resource(docs, "PersistentVolume", "bitcomputer-certificates")
        self.assertEqual(images["spec"]["csi"]["volumeHandle"], "fs-0123456789abcdef0::fsap-images")
        self.assertEqual(certs["spec"]["csi"]["volumeHandle"], "fs-0123456789abcdef0::fsap-certificates")
        spring = deployment(docs, "spring-boot")
        mounts = {item["name"]: item["mountPath"] for item in spring["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]}
        self.assertEqual(mounts["certificates"], "/app/certificates")


JAVA_AGENT = "-javaagent:/opt/otel/opentelemetry-javaagent.jar"
# 앱 → runtime. 여기 없는 Deployment(frontend·flask-radiology·arangodb)는 계측하지 않는다.
INSTRUMENTED = {
    "spring-boot": "java",
    "llm-gateway": "python",
    "prescription-api": "python",
    "certificate-api": "python",
    "validation-agent": "python",
    "xraygraph": "python",
}
OTEL_NAMES = {"HOST_IP", "POD_IP", "OTEL_SERVICE_NAME", "OTEL_EXPORTER_OTLP_ENDPOINT",
              "OTEL_EXPORTER_OTLP_PROTOCOL", "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE",
              "OTEL_RESOURCE_ATTRIBUTES", "OTEL_LOGS_EXPORTER",
              "OTEL_PYTHON_LOG_CORRELATION", "JAVA_TOOL_OPTIONS",
              "LOGGING_STRUCTURED_FORMAT_CONSOLE", "SPRING_JPA_SHOW_SQL"}


def deployment(docs, name):
    # resource() 는 접두 매칭이라 이름이 겹치는 앱을 가를 수 없다 - 여기서는 정확히 맞춘다.
    return next(doc for doc in docs if doc["kind"] == "Deployment" and doc["metadata"]["name"] == name)


def container_env(docs, name):
    return deployment(docs, name)["spec"]["template"]["spec"]["containers"][0].get("env") or []


def env_map(docs, name):
    return {e["name"]: e for e in container_env(docs, name)}


def render_with(values, *overrides):
    with tempfile.TemporaryDirectory() as directory:
        override = Path(directory) / "override.yaml"
        override.write_text(yaml.safe_dump(values), encoding="utf-8")
        return render("-f", str(override), *overrides)


def merged_values(*files):
    """helm 과 같은 규칙으로 values 파일을 겹친다 - 맵은 합치고, 리스트·스칼라는 바꾸고, null 은 지운다."""
    def merge(base, override):
        for key, value in override.items():
            if value is None:
                base.pop(key, None)
            elif isinstance(value, dict) and isinstance(base.get(key), dict):
                merge(base[key], value)
            else:
                base[key] = copy.deepcopy(value)
        return base

    result = {}
    for relative in files:
        merge(result, yaml.safe_load((ROOT / relative).read_text(encoding="utf-8")) or {})
    return result


class AppObservabilityEnv(unittest.TestCase):
    """observability 스위치가 앱 컨테이너 env 에 OTel 변수를 넣고, 끄면 아무것도 바꾸지 않는다."""

    @classmethod
    def setUpClass(cls):
        # 끈 상태를 envs/prod 값에 기대지 않는다 - envs/prod 에서 스위치를 켜는 PR 에서도 같은 테스트가 돈다.
        # 브라우저 RUM 은 별도 스위치(observability.rum)라 이 클래스는 끈 상태로 고정하고 서버 OTel 만 본다.
        cls.off = render("--set", "observability.enabled=false", "--set", "observability.rum.enabled=false")
        cls.on = render("--set", "observability.enabled=true", "--set", "observability.rum.enabled=false")
        prod = yaml.safe_load((ROOT / "envs/prod/values.yaml").read_text(encoding="utf-8"))
        cls.tags = {name: app["image"]["tag"] for name, app in prod["apps"].items()}

    def test_disabled_injects_nothing(self):
        for doc in self.off:
            if doc["kind"] != "Deployment":
                continue
            names = {e["name"] for e in doc["spec"]["template"]["spec"]["containers"][0].get("env") or []}
            self.assertFalse(names & OTEL_NAMES, doc["metadata"]["name"])
        self.assertEqual(container_env(self.off, "certificate-api"),
                         [{"name": "CERTIFICATE_RABBITMQ_ENABLED", "value": "true"}])

    def test_disabled_app_env_is_exactly_values(self):
        # 끄면 헬퍼가 apps.<name>.env 를 그대로 돌려줘야 스위치가 없던 차트와 렌더가 같다(병합해도
        # 파드가 재기동하지 않는다). 헬퍼가 손대는 곳은 컨테이너 env 뿐이라 거기를 values 와 대조한다.
        apps = merged_values("charts/bitcomputer/values.yaml", "envs/prod/values.yaml")["apps"]
        checked = set()
        for doc in self.off:
            name = doc["metadata"]["name"]
            if doc["kind"] != "Deployment" or name not in apps:
                continue   # arangodb 는 apps 가 아니라 arangodb.yaml 이 env 를 직접 쓴다
            container = doc["spec"]["template"]["spec"]["containers"][0]
            expected = apps[name].get("env")
            if expected:
                self.assertEqual(container.get("env"), expected, name)
            else:
                self.assertNotIn("env", container, name)
            checked.add(name)
        self.assertLessEqual(set(INSTRUMENTED), checked)

    def test_enabling_changes_only_container_env(self):
        # 켜도 env 말고는(이미지·프로브·checksum/config 등) 그대로여야 한다.
        for name in INSTRUMENTED:
            # setUpClass 의 렌더를 다른 테스트가 같이 쓴다 - 복사본에서 env 를 뺀다.
            before = copy.deepcopy(deployment(self.off, name))
            after = copy.deepcopy(deployment(self.on, name))
            for doc in (before, after):
                doc["spec"]["template"]["spec"]["containers"][0].pop("env", None)
            self.assertEqual(before, after, name)
        others = [(d["kind"], d["metadata"]["name"]) for d in self.off
                  if not (d["kind"] == "Deployment" and d["metadata"]["name"] in INSTRUMENTED)]
        for kind, name in others:
            self.assertEqual(
                next(d for d in self.off if d["kind"] == kind and d["metadata"]["name"] == name),
                next(d for d in self.on if d["kind"] == kind and d["metadata"]["name"] == name),
                f"{kind}/{name}")

    def test_host_ip_comes_first_and_endpoint_uses_it(self):
        for name in INSTRUMENTED:
            env = container_env(self.on, name)
            self.assertEqual(env[0], {"name": "HOST_IP", "valueFrom": {
                "fieldRef": {"apiVersion": "v1", "fieldPath": "status.hostIP"}}}, name)
            # OTEL_RESOURCE_ATTRIBUTES 의 $(POD_IP) 가 펼쳐지려면 이것도 앞에 있어야 한다.
            self.assertEqual(env[1], {"name": "POD_IP", "valueFrom": {
                "fieldRef": {"apiVersion": "v1", "fieldPath": "status.podIP"}}}, name)
            values = env_map(self.on, name)
            self.assertEqual(values["OTEL_EXPORTER_OTLP_ENDPOINT"]["value"], "http://$(HOST_IP):4317")
            self.assertEqual(values["OTEL_EXPORTER_OTLP_PROTOCOL"]["value"], "grpc")
            # gateway Collector 가 replicaCount: 2 로 돌고 gRPC max_connection_age 로 커넥션이
            # 주기적으로 옮겨 다닌다. Datadog exporter 의 cumulative→delta 변환 상태는 인스턴스별이라
            # cumulative 로 내보내면 같은 시리즈 포인트가 두 인스턴스를 오가며 최대 2배로 이중 집계된다.
            # 에이전트가 delta 로 내보내면 게이트웨이 인스턴스가 바뀌어도 상태를 쌓을 필요가 없어
            # 이중 집계가 없다 - Datadog 도 delta 를 권장한다.
            self.assertEqual(values["OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE"]["value"], "delta")
            self.assertEqual(values["OTEL_LOGS_EXPORTER"]["value"], "none")

    def test_service_name_and_version_follow_deployment_and_tag(self):
        for name in INSTRUMENTED:
            values = env_map(self.on, name)
            self.assertEqual(values["OTEL_SERVICE_NAME"]["value"], name)
            self.assertEqual(values["OTEL_RESOURCE_ATTRIBUTES"]["value"],
                             f"deployment.environment=prod,service.version={self.tags[name]},k8s.pod.ip=$(POD_IP)")

    def test_java_tool_options_only_on_java_runtime(self):
        for name, runtime in INSTRUMENTED.items():
            values = env_map(self.on, name)
            if runtime == "java":
                self.assertEqual(values["JAVA_TOOL_OPTIONS"]["value"], JAVA_AGENT)
                self.assertNotIn("OTEL_PYTHON_LOG_CORRELATION", values)
                # 스위치를 켜면 JSON 로그도 켜진다는 뜻을 python 과 맞춘다.
                self.assertEqual(values["LOGGING_STRUCTURED_FORMAT_CONSOLE"]["value"], "logstash")
                self.assertEqual(values["SPRING_JPA_SHOW_SQL"]["value"], "false")
            else:
                self.assertNotIn("JAVA_TOOL_OPTIONS", values, name)
                self.assertEqual(values["OTEL_PYTHON_LOG_CORRELATION"]["value"], "true")
                self.assertNotIn("LOGGING_STRUCTURED_FORMAT_CONSOLE", values, name)
                self.assertNotIn("SPRING_JPA_SHOW_SQL", values, name)

    def test_uninstrumented_apps_are_untouched(self):
        for name in ("frontend", "flask-radiology", "arangodb"):
            self.assertEqual(container_env(self.on, name), container_env(self.off, name), name)

    def test_existing_env_is_kept_after_otel_vars(self):
        env = container_env(self.on, "certificate-api")
        self.assertEqual(env[-1], {"name": "CERTIFICATE_RABBITMQ_ENABLED", "value": "true"})
        names = [e["name"] for e in env]
        self.assertEqual(len(names), len(set(names)))

    def test_existing_java_tool_options_in_app_env_are_merged(self):
        docs = render_with({"apps": {"spring-boot": {"env": [
            {"name": "JAVA_TOOL_OPTIONS", "value": "-XX:MaxRAMPercentage=75"},
            {"name": "FOO", "value": "bar"}]}}}, "--set", "observability.enabled=true")
        env = container_env(docs, "spring-boot")
        options = [e for e in env if e["name"] == "JAVA_TOOL_OPTIONS"]
        self.assertEqual(options, [{"name": "JAVA_TOOL_OPTIONS",
                                    "value": f"{JAVA_AGENT} -XX:MaxRAMPercentage=75"}])
        self.assertEqual(env[-2:], [options[0], {"name": "FOO", "value": "bar"}])

    def test_app_env_java_tool_options_stay_in_place(self):
        # 앞에 둔 FOO 를 $(FOO) 로 참조한다. 끌어올리면 kubelet 이 펼치지 못해 글자 그대로 남는다.
        values = {"apps": {"spring-boot": {"env": [
            {"name": "FOO", "value": "a"},
            {"name": "JAVA_TOOL_OPTIONS", "value": "-Dfoo=$(FOO)"}]}}}
        env = container_env(render_with(values, "--set", "observability.enabled=true"), "spring-boot")
        self.assertEqual(env[-2:], [{"name": "FOO", "value": "a"},
                                    {"name": "JAVA_TOOL_OPTIONS", "value": f"{JAVA_AGENT} -Dfoo=$(FOO)"}])
        self.assertEqual([e["name"] for e in env].count("JAVA_TOOL_OPTIONS"), 1)

    def test_existing_java_tool_options_in_config_are_merged(self):
        # env 는 envFrom(ConfigMap)을 덮는다 - 합치지 않으면 ConfigMap 의 옵션이 사라진다.
        docs = render("--set", "observability.enabled=true",
                      "--set-string", "config.JAVA_TOOL_OPTIONS=-Xss1m")
        self.assertEqual(env_map(docs, "spring-boot")["JAVA_TOOL_OPTIONS"]["value"], f"{JAVA_AGENT} -Xss1m")
        # 앱 env 에 없으면 OTel 묶음의 9번째 자리에 들어간다.
        self.assertEqual(container_env(docs, "spring-boot")[8]["name"], "JAVA_TOOL_OPTIONS")

    def test_config_java_tool_options_keep_literal_dollar(self):
        # ConfigMap(envFrom) 값은 kubelet 이 펼치지 않는다. env value 로 옮길 때 $ 를 $$ 로 바꿔야 뜻이 같다.
        docs = render_with({"config": {"JAVA_TOOL_OPTIONS": "-Dx=$$ -Dy=$(TZ)"}}, "--set", "observability.enabled=true")
        self.assertEqual(env_map(docs, "spring-boot")["JAVA_TOOL_OPTIONS"]["value"],
                         f"{JAVA_AGENT} -Dx=$$$$ -Dy=$$(TZ)")

    def test_java_tool_options_from_value_from_fails(self):
        with self.assertRaises(AssertionError) as ctx:
            render_with({"apps": {"spring-boot": {"env": [{"name": "JAVA_TOOL_OPTIONS", "valueFrom": {
                "configMapKeyRef": {"name": "x", "key": "y"}}}]}}}, "--set", "observability.enabled=true")
        self.assertIn("valueFrom", str(ctx.exception))

    def test_per_app_switch_and_service_name_override(self):
        docs = render("--set", "observability.enabled=true",
                      "--set", "apps.xraygraph.observability.enabled=false",
                      "--set-string", "apps.spring-boot.observability.serviceName=emr-api")
        self.assertEqual(container_env(docs, "xraygraph"), container_env(self.off, "xraygraph"))
        self.assertEqual(env_map(docs, "spring-boot")["OTEL_SERVICE_NAME"]["value"], "emr-api")

    def test_reserved_name_in_app_env_fails(self):
        with self.assertRaises(AssertionError) as ctx:
            render_with({"apps": {"spring-boot": {"env": [{"name": "OTEL_SERVICE_NAME", "value": "x"}]}}},
                        "--set", "observability.enabled=true")
        self.assertIn("OTEL_SERVICE_NAME", str(ctx.exception))
        # java 전용으로 넣는 이름도 예약이다 - 조용히 둘이 되지 않게 막는다.
        with self.subTest(name="SPRING_JPA_SHOW_SQL"):
            with self.assertRaises(AssertionError) as ctx:
                render_with({"apps": {"spring-boot": {"env": [{"name": "SPRING_JPA_SHOW_SQL", "value": "true"}]}}},
                            "--set", "observability.enabled=true")
            self.assertIn("SPRING_JPA_SHOW_SQL", str(ctx.exception))
        # delta temporality 도 차트가 넣는 값이라 앱이 덮어쓸 수 없다.
        with self.subTest(name="OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE"):
            with self.assertRaises(AssertionError) as ctx:
                render_with({"apps": {"spring-boot": {"env": [
                    {"name": "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE", "value": "cumulative"}]}}},
                            "--set", "observability.enabled=true")
            self.assertIn("OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE", str(ctx.exception))

    def test_enabled_app_without_runtime_fails(self):
        with self.assertRaises(AssertionError) as ctx:
            render("--set", "observability.enabled=true", "--set", "apps.frontend.observability.enabled=true")
        self.assertIn("runtime", str(ctx.exception))


class MvpAppsSurviveNodeDrain(unittest.TestCase):
    """무중단 대상(frontend·spring-boot)만 PDB 와 preStop 을 갖는다."""

    MVP = ("frontend", "spring-boot")

    @classmethod
    def setUpClass(cls):
        cls.prod = render()

    def test_mvp_apps_have_pdb_matching_their_pods(self):
        for name in self.MVP:
            with self.subTest(app=name):
                pdb = resource(self.prod, "PodDisruptionBudget", name)
                deploy = resource(self.prod, "Deployment", name)
                self.assertEqual(pdb["spec"]["minAvailable"], 1)
                # selector 가 파드 라벨과 어긋나면 PDB 는 아무것도 지키지 않는다.
                self.assertEqual(pdb["spec"]["selector"]["matchLabels"],
                                 deploy["spec"]["selector"]["matchLabels"])
                # 레플리카가 minAvailable 보다 많아야 노드를 비울 수 있다.
                hpa = resource(self.prod, "HorizontalPodAutoscaler", name)
                self.assertGreater(hpa["spec"]["minReplicas"], pdb["spec"]["minAvailable"])

    def test_only_mvp_apps_have_pdb(self):
        names = {doc["metadata"]["name"] for doc in self.prod
                 if doc["kind"] == "PodDisruptionBudget"}
        self.assertEqual(names, set(self.MVP))

    def test_mvp_apps_sleep_before_termination(self):
        for name in self.MVP:
            with self.subTest(app=name):
                spec = resource(self.prod, "Deployment", name)["spec"]["template"]["spec"]
                sleep = spec["containers"][0]["lifecycle"]["preStop"]["sleep"]["seconds"]
                grace = spec.get("terminationGracePeriodSeconds", 30)
                self.assertGreater(sleep, 0)
                self.assertLess(sleep, grace)


if __name__ == "__main__":
    unittest.main()
