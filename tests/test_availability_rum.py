"""내부 가용성 검사와 브라우저 RUM 설정의 렌더 계약. 외부 서비스는 호출하지 않는다."""
import copy
import tempfile
import unittest
from pathlib import Path

import yaml

from test_chart import ROOT, render, resource


class InternalAvailability(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.values = yaml.safe_load((ROOT / "envs/prod/observability/cluster-values.yaml").read_text(encoding="utf-8"))
        cls.config = cls.values["alternateConfig"]

    def test_http_checks_match_declared_service_ports_and_health_paths(self):
        receiver = self.config["receivers"]["http_check/internal_availability"]
        self.assertEqual(receiver["collection_interval"], "60s")
        app_values = yaml.safe_load((ROOT / "charts/bitcomputer/values.yaml").read_text(encoding="utf-8"))
        targets = receiver["targets"]
        self.assertEqual(len(targets), 3)
        for name, target in zip(("frontend", "spring-boot", "xraygraph"), targets):
            app = app_values["apps"][name]
            path = app["probes"]["readiness"]["path"]
            self.assertEqual(target["endpoint"], f"http://{name}.bitcomputer.svc.cluster.local:{app['port']}{path}")
            self.assertEqual(target["method"], "GET")
            self.assertEqual(target["timeout"], "5s")
            self.assertNotIn("headers", target)

    def test_mysql_success_uses_existing_readonly_connection_and_is_not_a_failure_gauge(self):
        receiver = self.config["receivers"]["sql_query"]
        check = next(q for q in receiver["queries"] if q["sql"].strip() == "SELECT 1 AS available")
        metric = check["metrics"][0]
        self.assertEqual(metric["metric_name"], "emr.availability.mysql.read_success")
        self.assertEqual(metric["data_type"], "gauge")
        self.assertEqual(metric["static_attributes"]["check_scope"], "collector_mysql_readonly")
        self.assertEqual(receiver["additional_params"]["tls"], "true")
        self.assertEqual(receiver["username"], "${env:OTEL_DB_USERNAME}")
        self.assertEqual(len(self.values["extraEnvsFrom"]), 2)

    def test_success_and_failure_update_the_same_http_status_series(self):
        transform = self.config["processors"]["transform/http_availability"]
        statements = transform["metric_statements"][0]["statements"]
        self.assertEqual(statements, ['delete_key(attributes, "http.status_code") where metric.name == "httpcheck.status"'])
        pipeline = self.config["service"]["pipelines"]["metrics"]
        self.assertIn("http_check/internal_availability", pipeline["receivers"])
        self.assertLess(pipeline["processors"].index("transform/http_availability"), pipeline["processors"].index("batch"))


class BrowserRumRuntime(unittest.TestCase):
    settings = {"enabled": True, "applicationId": "11111111-2222-4333-8444-555555555555",
                "clientToken": "pub" + "a" * 32, "site": "ap1.datadoghq.com"}

    def render_rum(self, settings=None, app_env=None):
        values = {"observability": {"enabled": False, "rum": copy.deepcopy(settings or self.settings)}}
        if app_env is not None:
            values["apps"] = {"frontend": {"env": app_env}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rum-values.yaml"
            path.write_text(yaml.safe_dump(values), encoding="utf-8")
            return render("-f", str(path))

    def test_disabled_default_does_not_inject_browser_settings(self):
        # envs/prod 는 RUM 을 켰다(1b751ad). 끈 상태를 prod 값에 기대지 않고 직접 끈다.
        for doc in render("--set", "observability.rum.enabled=false"):
            if doc["kind"] != "Deployment":
                continue
            for container in doc["spec"]["template"]["spec"]["containers"]:
                self.assertFalse(any(e["name"].startswith("RUM_") for e in container.get("env", [])))

    def test_enabled_runtime_settings_are_frontend_only_and_independent_of_server_otel(self):
        docs = self.render_rum()
        expected = {"RUM_ENABLED": "true", "RUM_APPLICATION_ID": self.settings["applicationId"],
                    "RUM_CLIENT_TOKEN": self.settings["clientToken"], "RUM_SITE": self.settings["site"]}
        for doc in docs:
            if doc["kind"] != "Deployment":
                continue
            for container in doc["spec"]["template"]["spec"]["containers"]:
                actual = {e["name"]: e.get("value") for e in container.get("env", []) if e["name"].startswith("RUM_")}
                self.assertEqual(actual, expected if doc["metadata"]["name"] == "frontend" else {})
        config = resource(docs, "ConfigMap", "bitcomputer-config")["data"]
        self.assertFalse(any(k.startswith("RUM_") for k in config))

    def test_incomplete_or_non_browser_credentials_fail_before_deployment(self):
        for key, value in (("applicationId", ""), ("applicationId", "00000000-0000-0000-0000-000000000000"),
                           ("clientToken", ""), ("clientToken", "server-api-key"), ("site", "datadoghq.com")):
            with self.subTest(key=key, value=value):
                values = {**self.settings, key: value}
                with self.assertRaises(AssertionError):
                    self.render_rum(values)

    def test_ambiguous_app_env_cannot_override_chart_owned_runtime_setting(self):
        with self.assertRaises(AssertionError):
            self.render_rum(app_env=[{"name": "RUM_ENABLED", "value": "false"}])


if __name__ == "__main__":
    unittest.main()
