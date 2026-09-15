"""렌더된 차트의 계약 테스트. AWS·쿠버네티스 접근이 필요 없다.

seed-xray Job 이 xraygraph Deployment 와 같은 모델 로더(initContainers)·
스토리지(volumes/volumeMounts) 를 쓰는지, 그리고 그 값이나 seed 결과를 바꾸는
ConfigMap 키가 바뀌면 Job 이름이 바뀌어 새 Job 이 만들어지는지를 본다
(charts/bitcomputer/templates/seed-jobs.yaml 참고).
"""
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


class SeedXraySpecMatchesRuntime(unittest.TestCase):
    """seed-xray Job 이 xraygraph Deployment 와 같은 모델 로더·스토리지를 쓴다."""

    @classmethod
    def setUpClass(cls):
        cls.prod = render()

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
        cls.prod = render()

    def _seed_job_name(self, docs):
        return resource(docs, "Job", "seed-xray-")["metadata"]["name"]

    def test_same_values_keep_seed_job_name(self):
        repeated = render()
        self.assertEqual(self._seed_job_name(self.prod), self._seed_job_name(repeated))

    def test_init_container_image_change_creates_new_seed_job(self):
        # squid-loader 는 flask-radiology 이미지를 그대로 쓴다 - 그 태그가 바뀌면
        # initContainers 값 자체가 바뀐다.
        changed = render("--set-string", "apps.flask-radiology.image.tag=sha-review")
        before_name = self._seed_job_name(self.prod)
        after = resource(changed, "Job", "seed-xray-")
        self.assertNotEqual(before_name, after["metadata"]["name"])
        loader = after["spec"]["template"]["spec"]["initContainers"][0]
        self.assertTrue(loader["image"].endswith(":sha-review"))

    def test_relevant_config_key_change_creates_new_seed_job(self):
        # USE_TORCH_ANOMALY 는 mock/real anomaly 를 가르는 토글이다 - 이 값이
        # 바뀌면 seed 가 만드는 코퍼스 자체가 달라지므로 Job 이 다시 돌아야 한다.
        changed = render("--set-string", "config.USE_TORCH_ANOMALY=false")
        self.assertNotEqual(self._seed_job_name(self.prod), self._seed_job_name(changed))

    def test_unrelated_config_key_change_keeps_seed_job_name(self):
        # LLM_BEDROCK_MODEL 은 xray seed 와 무관하다 - 바뀌어도 Job 을 다시
        # 돌릴 이유가 없으므로 이름이 그대로여야 한다(불필요한 재적재 방지).
        changed = render("--set-string", "config.LLM_BEDROCK_MODEL=review-model")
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
            changed = render("-f", str(override))
        before = resource(self.prod, "Job", "seed-xray-")
        after = resource(changed, "Job", "seed-xray-")
        self.assertNotEqual(before["metadata"]["name"], after["metadata"]["name"])
        pod = after["spec"]["template"]["spec"]
        after_volumes = {v["name"]: v for v in pod["volumes"]}
        self.assertEqual({v["name"] for v in pod["volumes"]}, {"storage", "weights"})
        self.assertEqual(after_volumes["storage"]["persistentVolumeClaim"]["claimName"], "review-storage")

    def test_seed_job_name_stays_within_63_chars(self):
        for docs in (self.prod, render("--set-string", "apps.flask-radiology.image.tag=sha-review")):
            name = self._seed_job_name(docs)
            self.assertLessEqual(len(name), 63, name)

    def test_long_image_tag_does_not_truncate_away_the_hash(self):
        # 태그를 자르지 않고 그대로 이어 붙이면 63자 제한(trunc 63)이 뒤에 오는
        # 해시까지 통째로 잘라내, 해시가 바뀌어도 이름이 그대로인 상태가 될 수
        # 있다 - 태그를 먼저 잘라 해시가 항상 이름 끝에 남게 한다.
        long_tag = "sha-" + "a" * 80
        changed = render("--set-string", f"apps.xraygraph.image.tag={long_tag}")
        name = self._seed_job_name(changed)
        self.assertLessEqual(len(name), 63, name)
        self.assertRegex(name, r"-[0-9a-f]{8}$", name)


if __name__ == "__main__":
    unittest.main()
