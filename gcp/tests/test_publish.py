import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from publish import image_plan, chart_fingerprint, check_existing_digest, PublishError


class PublishTests(unittest.TestCase):
    def test_mirror_inventory_is_complete_and_has_no_aws_source(self):
        manifest = json.loads((Path(__file__).resolve().parents[1] / 'artifacts.json').read_text())
        self.assertEqual({i['name'] for i in manifest['images']}, {'argocd', 'argocd-redis', 'external-secrets', 'cloud-sql-proxy'})
        commands = image_plan(manifest, 'asia-northeast3-docker.pkg.dev/example-project/emr-mirror')
        self.assertEqual(len(commands), 4)
        for source, target, digest in commands:
            self.assertIn('@sha256:', source)
            self.assertNotIn('amazonaws', source)
            self.assertTrue(target.startswith('asia-northeast3-docker.pkg.dev/example-project/emr-mirror/'))
            self.assertEqual(source.split('@')[1], digest)

    def test_immutable_tag_can_only_reuse_exact_digest(self):
        self.assertEqual(check_existing_digest('sha256:' + 'a' * 64, 'sha256:' + 'a' * 64), 'reuse')
        self.assertEqual(check_existing_digest(None, 'sha256:' + 'a' * 64), 'publish')
        with self.assertRaises(PublishError):
            check_existing_digest('sha256:' + 'b' * 64, 'sha256:' + 'a' * 64)

    def test_changed_tag_or_unpinned_source_is_rejected(self):
        bad = {'images': [{'name': 'argocd', 'tag': 'latest', 'source': 'quay.io/argoproj/argocd:latest'}]}
        with self.assertRaises(PublishError):
            image_plan(bad, 'asia-northeast3-docker.pkg.dev/example-project/emr-mirror')

    def test_helm_repack_timestamps_are_ignored_but_changed_content_is_not(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for index, payload in enumerate((b'v1', b'v1', b'v2')):
                path = Path(directory) / f'{index}.tgz'
                with tarfile.open(path, 'w:gz') as archive:
                    member = tarfile.TarInfo('chart/Chart.yaml')
                    member.size = len(payload)
                    member.mtime = index + 100
                    archive.addfile(member, io.BytesIO(payload))
                paths.append(path)
            self.assertEqual(chart_fingerprint(paths[0]), chart_fingerprint(paths[1]))
            self.assertNotEqual(chart_fingerprint(paths[0]), chart_fingerprint(paths[2]))


if __name__ == '__main__':
    unittest.main()
