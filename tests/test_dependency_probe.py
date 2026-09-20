import importlib.util
import pathlib
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('dependency_probe', ROOT / 'scripts/dependency_probe.py')
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        probe.ACTIVE.clear()

    def test_redis_requires_pong_and_does_not_read_keys(self):
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen()
            captured = []
            def reply():
                connection, _ = server.accept()
                with connection:
                    captured.append(connection.recv(1024))
                    connection.sendall(b'+PONG\r\n')
            thread = threading.Thread(target=reply)
            thread.start()
            with patch.dict('os.environ', {'REDIS_HOST': '127.0.0.1', 'REDIS_PORT': str(server.getsockname()[1])}, clear=True):
                probe.redis_ping()
            thread.join(2)
            self.assertEqual(captured, [b'*1\r\n$4\r\nPING\r\n'])

    def test_file_roundtrip_preserves_business_files_and_removes_own_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            patient_file = root / 'patient.jpg'
            patient_file.write_bytes(b'not touched')
            probe.file_roundtrip(root)
            self.assertEqual(patient_file.read_bytes(), b'not touched')
            self.assertEqual(list((root / '.emr-observability').iterdir()), [])

    def test_probe_directory_symlink_is_refused(self):
        if not hasattr(pathlib.Path, 'symlink_to'):
            self.skipTest('no symlinks')
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            other = root / 'business'
            other.mkdir()
            try:
                (root / '.emr-observability').symlink_to(other, target_is_directory=True)
            except OSError:
                self.skipTest('symlink privilege unavailable')
            with self.assertRaises(ValueError):
                probe.file_roundtrip(root)

    def test_failed_check_is_zero_and_exception_message_is_not_recorded(self):
        with patch.object(probe.subprocess, 'Popen') as factory:
            factory.return_value.wait.return_value = 1
            result = probe.run_check('redis')
        self.assertEqual(result['success'], 0)
        self.assertEqual(result['reason'], 'check_failed')
        self.assertNotIn('secret', str(result))
        self.assertNotIn('private', str(result))

    def test_timeout_is_bounded_and_distinct_from_missing(self):
        with patch.object(probe.subprocess, 'Popen') as factory:
            factory.return_value.wait.side_effect = probe.subprocess.TimeoutExpired('probe', 8)
            result = probe.run_check('mq')
        self.assertEqual(result['success'], 0)
        self.assertEqual(result['reason'], 'timeout')
        self.assertLess(abs(result['completed_at'] - time.time()), 2)

    def test_success_has_current_timestamp(self):
        with patch.object(probe.subprocess, 'Popen') as factory:
            factory.return_value.wait.return_value = 0
            result = probe.run_check('images-storage')
        self.assertEqual(result['success'], 1)
        self.assertEqual(result['reason'], 'ok')
        self.assertGreaterEqual(result['duration_ms'], 0)

    def test_timed_out_child_is_not_replaced_while_still_running(self):
        with patch.object(probe.subprocess, 'Popen') as factory:
            factory.return_value.wait.side_effect = probe.subprocess.TimeoutExpired('probe', 8)
            factory.return_value.poll.return_value = None
            probe.run_check('mq')
            self.assertEqual(probe.run_check('mq')['reason'], 'timeout')
            self.assertEqual(factory.call_count, 1)

    def test_manifest_only_adds_probe_and_uses_narrow_secret_references(self):
        docs = list(yaml.safe_load_all((ROOT / 'platform/observability/dependency-probe.yaml').read_text(encoding='utf-8')))
        self.assertEqual([d['kind'] for d in docs], ['ConfigMap', 'Deployment'])
        self.assertEqual(docs[0]['data']['probe.py'], (ROOT / 'scripts/dependency_probe.py').read_text(encoding='utf-8'))
        pod = docs[1]['spec']['template']['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertTrue(pod['securityContext']['runAsNonRoot'])
        container = pod['containers'][0]
        self.assertNotIn('envFrom', container)
        self.assertEqual({e['name'] for e in container['env'] if 'secretKeyRef' in e.get('valueFrom', {})}, {'RABBITMQ_PASSWORD'})
        self.assertEqual(container['command'], ['python','/probe/probe.py'])
        self.assertEqual({v['persistentVolumeClaim']['claimName'] for v in pod['volumes'] if 'persistentVolumeClaim' in v}, {'images-storage','xray-storage'})


if __name__ == '__main__':
    unittest.main()
