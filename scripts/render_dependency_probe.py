"""Regenerate the raw ConfigMap consumed by observability-resources."""
import hashlib
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
source = (ROOT / 'scripts/dependency_probe.py').read_text(encoding='utf-8')
digest = hashlib.sha256(source.encode()).hexdigest()[:16]
target = ROOT / 'platform/observability/dependency-probe.yaml'
template = (ROOT / 'scripts/dependency-probe-template.txt').read_text(encoding='utf-8')
target.write_text(template.replace('__DIGEST__', digest).replace('__SCRIPT__', '\n'.join('    ' + line if line else '' for line in source.splitlines())), encoding='utf-8')
