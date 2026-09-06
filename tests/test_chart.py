"""Rendered chart and mirror contracts; no AWS or Kubernetes access."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
HELM = os.environ.get("HELM_BINARY", "helm")
BASH = os.environ.get("BASH_BINARY", "bash")


def render(*overrides):
    result = subprocess.run(
        [HELM, "template", "bitcomputer", "charts/bitcomputer", "-n", "bitcomputer",
         "-f", "envs/prod/values.yaml", *overrides],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def resource(docs, kind, prefix):
    return next(doc for doc in docs if doc["kind"] == kind
                and doc["metadata"]["name"].startswith(prefix))


class ChartContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prod = render()

    def test_xray_seed_receives_runtime_model_loader(self):
        runtime = resource(self.prod, "Deployment", "xraygraph")["spec"]["template"]["spec"]
        seed = resource(self.prod, "Job", "seed-xray-")["spec"]["template"]["spec"]
        self.assertTrue(runtime["initContainers"])
        self.assertEqual(seed.get("initContainers", []), runtime["initContainers"])

    def test_xray_seed_uses_shared_storage_and_weights(self):
        seed = resource(self.prod, "Job", "seed-xray-")["spec"]["template"]["spec"]
        mounts = {item["mountPath"]: item["name"]
                  for item in seed["containers"][0].get("volumeMounts", [])}
        self.assertIn("/app/storage", mounts)
        self.assertIn("/app/weights", mounts)
        volumes = {item["name"]: item for item in seed["volumes"]}
        self.assertEqual(volumes[mounts["/app/storage"]]["persistentVolumeClaim"]["claimName"],
                         "xray-storage")
        self.assertIn("emptyDir", volumes[mounts["/app/weights"]])

    def test_model_image_change_creates_new_seed_job(self):
        changed = render("--set-string", "apps.flask-radiology.image.tag=sha-review")
        before = resource(self.prod, "Job", "seed-xray-")
        after = resource(changed, "Job", "seed-xray-")
        self.assertNotEqual(before["metadata"]["name"], after["metadata"]["name"])
        loader = after["spec"]["template"]["spec"]["initContainers"][0]
        self.assertTrue(loader["image"].endswith(":sha-review"))

    def test_config_only_change_updates_consuming_pod_templates(self):
        changed = render("--set-string", "config.LLM_BEDROCK_MODEL=review-model")
        config = resource(changed, "ConfigMap", "bitcomputer-config")
        self.assertEqual(config["data"]["LLM_BEDROCK_MODEL"], "review-model")
        checked = 0
        for doc in self.prod:
            if doc["kind"] != "Deployment":
                continue
            pod = doc["spec"]["template"]
            references = [ref for container in pod["spec"]["containers"]
                          for ref in container.get("envFrom", [])]
            if {"configMapRef": {"name": "bitcomputer-config"}} not in references:
                continue
            updated = resource(changed, "Deployment", doc["metadata"]["name"])
            with self.subTest(app=doc["metadata"]["name"]):
                self.assertTrue(pod != updated["spec"]["template"], "ConfigMap change must update the Pod template")
            checked += 1
        self.assertGreater(checked, 0)

    def test_mount_change_creates_new_seed_job(self):
        values = yaml.safe_load((ROOT / "charts/bitcomputer/values.yaml").read_text(encoding="utf-8"))
        volumes = values["apps"]["xraygraph"]["volumes"]
        volumes[0]["claim"] = "review-storage"
        with tempfile.TemporaryDirectory() as directory:
            override = Path(directory) / "volumes.yaml"
            override.write_text(yaml.safe_dump({"apps": {"xraygraph": {"volumes": volumes}}}), encoding="utf-8")
            changed = render("-f", str(override))
        before = resource(self.prod, "Job", "seed-xray-")
        after = resource(changed, "Job", "seed-xray-")
        self.assertNotEqual(before["metadata"]["name"], after["metadata"]["name"])
        pod = after["spec"]["template"]["spec"]
        self.assertEqual({v["name"] for v in pod["volumes"]}, {"storage", "weights"})
        self.assertEqual({m["mountPath"] for m in pod["containers"][0]["volumeMounts"]},
                         {"/app/storage", "/app/weights"})

    def test_same_values_keep_seed_job_name(self):
        repeated = render()
        before = resource(self.prod, "Job", "seed-xray-")
        after = resource(repeated, "Job", "seed-xray-")
        self.assertEqual(before["metadata"]["name"], after["metadata"]["name"])


class MirrorContracts(unittest.TestCase):
    def check(self, directory):
        env = os.environ.copy()
        if os.name == "nt":
            env["PATH"] = str(Path(BASH).resolve().parents[1] / "usr/bin") + os.pathsep + env["PATH"]
        return subprocess.run([BASH, "scripts/check-mirror-versions.sh"], cwd=directory,
                              env=env, capture_output=True, text=True, encoding="utf-8")

    def test_committed_mirror_declarations_match(self):
        result = self.check(ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_wrong_karpenter_oci_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory)
            for name in ("scripts", "argocd"):
                shutil.copytree(ROOT / name, copy / name)
            (copy / "charts/bitcomputer").mkdir(parents=True)
            shutil.copy2(ROOT / "charts/bitcomputer/values.yaml", copy / "charts/bitcomputer/values.yaml")
            path = copy / "argocd/platform-karpenter.yaml"
            app = yaml.safe_load(path.read_text(encoding="utf-8"))
            app["spec"]["source"]["repoURL"] += "/wrong-repository"
            path.write_text(yaml.safe_dump(app, sort_keys=False), encoding="utf-8")
            result = self.check(copy)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
