"""Copy one pinned Go module, verify original bytes, then apply a narrow patch."""
import hashlib
import json
from pathlib import Path
import shutil
import sys

here = Path(__file__).resolve().parent
build = Path(sys.argv[1]).resolve()
metadata = json.loads((build / 'module.json').read_text())
assert metadata['Sum'] == 'h1:xoHiaKYWfM/McRX72in3UCzooVSn94KsX8HFrnUvxgE='
target = build / 'patched-logsagentexporter'
if target.exists():
    target.chmod(0o755)
    for path in target.rglob('*'):
        if path.is_dir():
            path.chmod(0o755)
    shutil.rmtree(target)
shutil.copytree(metadata['Dir'], target)
target.chmod(0o755)
for path in target.rglob('*'):
    if path.is_file():
        path.chmod(0o644)
    else:
        path.chmod(0o755)
source = target / 'orchestrator_exporter.go'
assert hashlib.sha256(source.read_bytes()).hexdigest() == '4cc6da6ed744f10d1e41cccefae9898d986fda7cf105f69155adec5dcbfd4979'
shutil.copyfile(here / 'manifest_boundary.go', target / 'manifest_boundary.go')
if sys.argv[2] == 'baseline':
    sys.exit(0)
body = source.read_text()
old = 'result := logsmapping.TranslateK8sObjects(ld, e.orchestratorExporter.manifestCache, e.set.Logger)'
assert body.count(old) == 1
body = body.replace(old, '''safe, boundaryErr := minimizeObjectLogs(ld)
	// Per-attempt cache: upstream populates it before HTTP succeeds. Retaining it
	// across attempts silently discards retried snapshots. Within-batch dedup stays.
	result := logsmapping.TranslateK8sObjects(safe, logsmapping.NewManifestCache(), e.set.Logger)''')
old = '\t\t\t\tzap.Error(err))\n\t\t}'
assert body.count(old) == 1
body = body.replace(old, '\t\t\t\tzap.Error(err))\n\t\t\treturn err\n\t\t}')
old = '\treturn nil\n}\n\nfunc sendManifestPayload'
assert body.count(old) == 1
body = body.replace(old, '\treturn boundaryErr\n}\n\nfunc sendManifestPayload')
source.write_text(body)
shutil.copyfile(here / 'manifest_boundary.go', target / 'manifest_boundary.go')
source = target / 'logs_exporter.go'
assert hashlib.sha256(source.read_bytes()).hexdigest() == '11f7669565eb3edc75481530e162bbf43ccb53afc318bc4d77e0fe0a8d41fffa'
body = source.read_text()
old = '''if err := e.consumeRegularLogs(ctx, regularLogs); err != nil {
			errs = append(errs, err)
		}'''
assert body.count(old) == 1
body = body.replace(old, 'errs = append(errs, rejectObjectManifest())')
old = '''if err := e.consumeK8sObjects(ctx, k8sLogs); err != nil {
			errs = append(errs, err)
		}'''
assert body.count(old) == 1
body = body.replace(old, '''if err := e.consumeK8sObjects(ctx, k8sLogs); err != nil {
			// A retryable HTTP failure must not be joined with a permanent
			// scope rejection, which would stop retrying the valid siblings.
			return err
		}''')
source.write_text(body)
