import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


def read(path):
    return yaml.safe_load((ROOT / path).read_text(encoding='utf-8'))


def render(chart, values, namespace='bitcomputer'):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'values.json'
        path.write_text(json.dumps(values), encoding='utf-8')
        result = subprocess.run([os.environ.get('HELM_BINARY', 'helm'), 'template', 'emr-dr', str(chart),
                                 '--namespace', namespace, '--kube-version', '1.35.8', '-f', str(path)],
                                capture_output=True, text=True, encoding='utf-8', check=True)
    return [d for d in yaml.safe_load_all(result.stdout) if d]


class GitOpsTests(unittest.TestCase):
    def test_regional_filestore_can_render_in_argocd_without_forging_capabilities(self):
        values = read('gcp/tests/fixtures/active-values.json')
        docs = render(ROOT / 'charts/emr-gcp-dr', values)
        self.assertEqual({d['metadata']['name'] for d in docs if d['kind'] == 'Deployment'}, {'frontend', 'spring-boot'})
        for item in docs:
            if item['kind'] in ('PersistentVolume', 'PersistentVolumeClaim'):
                self.assertEqual(item['metadata']['annotations']['argocd.argoproj.io/sync-options'], 'Prune=false,Delete=false')
            if item['kind'] == 'Deployment':
                self.assertNotIn('replicas', item['spec'])
                spec = item['spec']['template']['spec']
                for container in spec['containers'] + spec.get('initContainers', []):
                    self.assertIn('-docker.pkg.dev/emr-dr-example/', container['image'])
                    self.assertIn('@sha256:', container['image'])

    def test_cdn_only_caches_versioned_next_static_assets(self):
        docs = render(ROOT / 'charts/emr-gcp-dr', read('gcp/tests/fixtures/active-values.json'))
        item = lambda kind, name: next(
            doc for doc in docs if doc['kind'] == kind and doc['metadata']['name'] == name)
        route = item('HTTPRoute', 'emr-dr')
        static = route['spec']['rules'][1]
        self.assertEqual(static['matches'][0]['path'], {'type': 'PathPrefix', 'value': '/_next/static/'})
        self.assertEqual(static['filters'][0]['type'], 'ExtensionRef')
        self.assertEqual(static['filters'][0]['extensionRef'], {
            'group': 'networking.gke.io', 'kind': 'GCPHTTPFilter', 'name': 'frontend-static-cdn'})
        policy = item('GCPHTTPFilter', 'frontend-static-cdn')['spec']['cachePolicy']
        self.assertEqual(policy['cacheMode'], 'CACHE_ALL_STATIC')
        self.assertFalse(policy['cacheKeyPolicy']['includeQueryString'])
        self.assertNotIn('filters', route['spec']['rules'][0])
        self.assertNotIn('filters', route['spec']['rules'][2])

    def test_cdn_rejects_unsupported_gke_version(self):
        values = read('gcp/tests/fixtures/active-values.json')
        values['filestore']['gkeVersion'] = '1.35.2-gke.1750999'
        with self.assertRaises(subprocess.CalledProcessError):
            render(ROOT / 'charts/emr-gcp-dr', values)

    def test_standby_has_no_app_compute_and_still_has_retained_storage(self):
        values = read('gcp/tests/fixtures/active-values.json')
        values['appEnabled'] = False
        docs = render(ROOT / 'charts/emr-gcp-dr', values)
        self.assertFalse(any(d['kind'] in ('Deployment', 'Job', 'HorizontalPodAutoscaler', 'PodDisruptionBudget') for d in docs))
        self.assertTrue(any(d['kind'] == 'PersistentVolume' for d in docs))

    def test_regional_storage_rejects_unverified_or_old_gke_version(self):
        for version in ('', '1.34.0', '1.33.4-gke.1171999', '1.32.9-gke.9999999'):
            values = read('gcp/tests/fixtures/active-values.json')
            values['filestore']['gkeVersion'] = version
            with self.subTest(version=version), self.assertRaises(subprocess.CalledProcessError):
                render(ROOT / 'charts/emr-gcp-dr', values)

    def test_argocd_all_pods_including_hook_and_init_use_private_digest(self):
        values = read('platform/gcp/argocd/values.yaml')
        docs = render(os.environ['ARGOCD_CHART_PATH'], values, 'argocd')
        pods = [d['spec']['template']['spec'] for d in docs if d['kind'] in ('Deployment', 'StatefulSet', 'Job')]
        self.assertGreaterEqual(len(pods), 5)
        self.assertTrue(any(d['kind'] == 'Job' for d in docs))
        for pod in pods:
            for container in pod['containers'] + pod.get('initContainers', []):
                self.assertTrue(container['image'].startswith(values['global']['image']['repository'].rsplit('/', 1)[0] + '/'))
                self.assertIn('@sha256:', container['image'])
        for service in [d for d in docs if d['kind'] == 'Service']:
            self.assertEqual(service['spec'].get('type', 'ClusterIP'), 'ClusterIP')

    def test_eso_mirror_and_generator_crd_are_available_before_repo_secrets(self):
        docs = render(os.environ['ESO_CHART_PATH'], read('platform/gcp/external-secrets/values.yaml'), 'external-secrets')
        deployments = [d for d in docs if d['kind'] == 'Deployment']
        self.assertEqual(len(deployments), 3)
        for deploy in deployments:
            for container in deploy['spec']['template']['spec']['containers']:
                self.assertIn('/emr-mirror/external-secrets:', container['image'])
                self.assertIn('@sha256:', container['image'])

    def test_large_eso_crds_cannot_use_client_side_apply(self):
        docs = render(os.environ['ESO_CHART_PATH'], read('platform/gcp/external-secrets/values.yaml'), 'external-secrets')
        oversized = [d for d in docs if d['kind'] == 'CustomResourceDefinition'
                     and len(json.dumps(d, separators=(',', ':')).encode('utf-8')) > 262144]
        self.assertTrue(oversized, '고정된 ESO 차트에서 큰 CRD를 실제로 렌더해야 합니다')
        options = read('gcp/argocd/platform-external-secrets.yaml')['spec']['syncPolicy']['syncOptions']
        self.assertIn('ServerSideApply=true', options)

    def test_gcp_application_roots_are_independent_of_aws_root(self):
        root = read('gcp/bootstrap/root-app.yaml')
        self.assertEqual(root['spec']['source']['path'], 'gcp/argocd')
        app = read('gcp/argocd/platform-bitcomputer.yaml')['spec']
        self.assertEqual(app['sources'][0]['targetRevision'], read('charts/emr-gcp-dr/Chart.yaml')['version'])
        self.assertEqual(app['sources'][0]['helm']['releaseName'], 'emr-dr')
        self.assertEqual(app['sources'][1]['targetRevision'], root['spec']['source']['targetRevision'])
        self.assertIs(type(read('envs/gcp-dr/values.yaml')['appEnabled']), bool)
        aws = read('argocd/platform-bitcomputer.yaml')['spec']['sources']
        self.assertNotIn('developerconnect', str(aws))

    def test_gcp_publishing_has_no_cluster_or_aws_write_permission(self):
        raw = (ROOT / '.github/workflows/gcp-artifacts.yml').read_text(encoding='utf-8')
        workflow = yaml.load(raw, Loader=yaml.BaseLoader)
        job = workflow['jobs']['publish']
        self.assertEqual(job['needs'], 'verify')
        self.assertEqual(job['environment'], 'gcp-dr')
        self.assertEqual(job['permissions'], {'contents': 'read', 'id-token': 'write'})
        for condition in ("github.event_name == 'workflow_dispatch'", "github.ref == 'refs/heads/main'", 'inputs.publish'):
            self.assertIn(condition, job['if'])
        self.assertNotIn('aws-actions/', raw)
        self.assertNotIn('kubectl', raw)
        self.assertNotIn('secrets.', raw)

    def test_chart_ci_does_not_validate_helm_values_as_kubernetes_resources(self):
        raw = (ROOT / '.github/workflows/chart.yml').read_text(encoding='utf-8')
        self.assertIn("! -path 'platform/gcp/*/values.yaml'", raw)
        self.assertIn('xargs -0 kubeconform', raw)


if __name__ == '__main__':
    unittest.main()
