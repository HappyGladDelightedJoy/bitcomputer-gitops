"""Render the opt-in object path: no cluster/AWS access, no production changes."""
from pathlib import Path
import unittest

import yaml

from test_observability import run, resource, relay, container
import test_observability as charts

ROOT = Path(__file__).resolve().parents[1]
VALUES = ROOT / "envs/prod/observability/orchestrator"


def setUpModule():
    charts.setUpModule()


def tearDownModule():
    charts.tearDownModule()


def render(role):
    output = run([charts.HELM, "template", f"otel-orchestrator-{role}", charts._chart,
                  "-n", "observability", "-f", str(VALUES / f"{role}-values.yaml")])
    return [doc for doc in yaml.safe_load_all(output.stdout) if doc]


class OrchestratorBoundaryTests(unittest.TestCase):
    def test_manual_applications_are_outside_root_discovery_and_do_not_autosync(self):
        root = yaml.safe_load((ROOT / "argocd/root-app.yaml").read_text(encoding="utf8"))
        source = root["spec"]["source"]
        self.assertFalse(source.get("directory", {}).get("recurse", False))
        discovered = {doc["metadata"]["name"] for file in (ROOT / source["path"]).glob("*.yaml")
                      for doc in yaml.safe_load_all(file.read_text(encoding="utf8")) if doc}
        for role in ("cluster", "gateway"):
            name = f"otel-orchestrator-{role}"
            app = yaml.safe_load((ROOT / f"argocd/staged/platform-{name}.yaml").read_text(encoding="utf8"))
            self.assertNotIn(name, discovered)
            self.assertNotIn("automated", app["spec"]["syncPolicy"])
            self.assertEqual(app["spec"]["destination"]["namespace"], "observability")
            source = next(s for s in app["spec"]["sources"] if s.get("chart"))
            self.assertEqual(source["helm"]["releaseName"], name)
            self.assertEqual(source["helm"]["valueFiles"],
                             [f"$values/envs/prod/observability/orchestrator/{role}-values.yaml"])

    def test_cluster_only_reads_objects_and_exports_to_isolated_gateway(self):
        docs = render("cluster")
        config = relay(docs)
        self.assertEqual(set(config["service"]["pipelines"]), {"logs/objects"})
        watched = set()
        for receiver in config["receivers"].values():
            watched.update(obj["name"] for obj in receiver["objects"])
        self.assertEqual(watched, {"pods", "nodes", "namespaces", "deployments", "replicasets",
                                   "daemonsets", "statefulsets", "horizontalpodautoscalers"})
        destination = config["exporters"]["otlp_grpc/objects"]["endpoint"]
        self.assertEqual(destination, "otel-orchestrator-gateway.observability.svc.cluster.local:4317")
        self.assertTrue(config["exporters"]["otlp_grpc/objects"]["tls"]["insecure"])
        for role in [d for d in docs if d["kind"] == "ClusterRole"]:
            for rule in role["rules"]:
                self.assertLessEqual(set(rule["verbs"]), {"get", "list", "watch"})
                self.assertFalse(set(rule.get("resources", [])) & {"secrets", "configmaps", "*"})
        pod = container(resource(docs, "Deployment", "otel-orchestrator-cluster"))
        env = {item["name"]: item for item in pod["env"]}
        self.assertEqual(env["K8S_NODE_NAME"]["valueFrom"]["fieldRef"]["fieldPath"], "spec.nodeName")
        self.assertFalse(any("secretKeyRef" in e.get("valueFrom", {}) for e in pod["env"]))
        self.assertNotIn("envFrom", pod)

    def test_gateway_has_no_kubernetes_privilege_and_reuses_eso_key(self):
        docs = render("gateway")
        deployment = resource(docs, "Deployment", "otel-orchestrator-gateway")
        pod = container(deployment)
        self.assertFalse(any(d["kind"] in ("ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding") for d in docs))
        self.assertFalse(deployment["spec"]["template"]["spec"]["automountServiceAccountToken"])
        env = {item["name"]: item for item in pod["env"]}
        self.assertEqual(env["DD_API_KEY"]["valueFrom"]["secretKeyRef"],
                         {"name": "datadog-api-key", "key": "DD_API_KEY"})
        self.assertIn("otelcol-orchestrator", pod["command"][0])
        version = (ROOT / "collectors/orchestrator/VERSION").read_text(encoding="utf8").strip()
        self.assertEqual(pod["image"].rsplit(":", 1)[1], version)
        config = relay(docs)
        self.assertEqual(set(config["service"]["pipelines"]), {"logs/objects"})
        exporter = config["exporters"]["datadog/objects"]
        self.assertFalse(exporter["host_metadata"]["enabled"])
        self.assertEqual(exporter["orchestrator_explorer"]["endpoint"],
                         "https://orchestrator.ap1.datadoghq.com/api/v2/orchmanif")
        self.assertTrue(exporter["orchestrator_explorer"]["enabled"])
        self.assertTrue(exporter["retry_on_failure"]["enabled"])
        self.assertEqual(exporter["retry_on_failure"]["max_elapsed_time"], "0s")
        self.assertEqual(exporter["sending_queue"]["storage"], "file_storage")
        self.assertNotIn("batch", config["processors"])

    def test_added_resources_cannot_overlap_existing_collectors(self):
        existing = set()
        for role in charts.COMPONENTS:
            existing.update((d["kind"], d["metadata"]["name"]) for d in charts.render(role))
        added = set()
        for role in ("cluster", "gateway"):
            docs = render(role)
            current = {(d["kind"], d["metadata"]["name"]) for d in docs}
            self.assertFalse(existing & current)
            self.assertFalse(added & current)
            added.update(current)
            deployment = next(d for d in docs if d["kind"] == "Deployment")
            self.assertEqual(deployment["spec"]["replicas"], 1)
            self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")
            pod = container(deployment)
            self.assertIn("memory", pod["resources"]["limits"])
            self.assertIn("cpu", pod["resources"]["requests"])
            self.assertFalse(deployment["spec"]["template"]["spec"].get("hostNetwork", False))
            self.assertFalse(pod.get("securityContext", {}).get("privileged", False))


if __name__ == "__main__":
    unittest.main()
