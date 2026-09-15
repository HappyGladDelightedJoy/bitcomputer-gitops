"""미러 목록의 계약 테스트. AWS·네트워크 접근이 필요 없다.

scripts/mirror-images.sh 가 미는 저장소와 mirror.yml 이 태그를 확인하는 저장소가
같은지, 차트가 실제로 들어가는 저장소와 멱등성 검사(image_tag_exists)가 보는
저장소가 같은지를 본다. 둘이 어긋나면 IMMUTABLE 저장소에 같은 태그를 다시 밀다가
재실행이 실패한다.
"""
import re
import shlex
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "mirror-images.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "mirror.yml"


def script_text():
    # Windows 체크아웃(core.autocrlf=true)은 CRLF 다 - 줄 이음(\)을 풀기 전에 맞춘다.
    return SCRIPT.read_text(encoding="utf-8").replace("\r\n", "\n")


def calls(function):
    text = re.sub(r"\\\n[ \t]*", " ", script_text())
    return [shlex.split(line.strip())[1:] for line in text.splitlines()
            if line.strip().startswith(function + " ")]


def mirrored_repositories():
    repositories = {args[1] for args in calls("mirror_image")}
    repositories |= {args[2] for args in calls("mirror_chart_oci")}
    repositories |= {args[3] for args in calls("mirror_chart_repo")}
    return repositories


class MirrorList(unittest.TestCase):
    def test_workflow_summary_lists_every_mirrored_repository(self):
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        step = next(s for s in workflow["jobs"]["mirror"]["steps"] if s.get("name") == "미러된 태그 확인")
        listed = set(re.findall(r"emr/mirror/[A-Za-z0-9._/-]+", step["run"]))
        self.assertEqual(listed, mirrored_repositories())

    def test_chart_lands_in_the_repository_the_skip_check_reads(self):
        for name, _url, _version, repository in calls("mirror_chart_repo"):
            self.assertEqual(repository, f"emr/mirror/{name}")
        for source, _version, repository in calls("mirror_chart_oci"):
            self.assertEqual(repository.rsplit("/", 1)[1], source.rsplit("/", 1)[1])

    def test_versions_are_pinned(self):
        versions = dict(re.findall(r'^([A-Z_]+(?:_VERSION|_IMAGE|_CHART))="([^"]*)"', script_text(), re.M))
        self.assertIn("OTEL_COLLECTOR_IMAGE", versions)
        self.assertIn("OTEL_COLLECTOR_CHART", versions)
        for name, value in versions.items():
            self.assertNotIn(value, ("", "latest"), name)
