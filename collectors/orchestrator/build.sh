#!/usr/bin/env bash
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
BUILD_DIR=${BUILD_DIR:-$HERE/.build}
mkdir -p "$BUILD_DIR"
MODULE=github.com/DataDog/datadog-agent/comp/otelcol/otlp/components/exporter/logsagentexporter
go mod download -json "$MODULE@v0.82.0" > "$BUILD_DIR/module.json"
python3 "$HERE/prepare.py" "$BUILD_DIR" "${PATCH_MODE:-patched}"
cp "$HERE/ocb.yaml" "$BUILD_DIR/ocb.yaml"
cd "$BUILD_DIR"
go run go.opentelemetry.io/collector/cmd/builder@v0.160.0 --config ocb.yaml --skip-compilation
cp "$HERE/manifest_boundary_test.go" patched-logsagentexporter/
case "${1:-build}" in
  test)
    pattern='^TestHostmap'
    if [[ "${PATCH_MODE:-patched}" == baseline ]]; then
      pattern='^TestHostmap(RetryAndWirePrivacy|RejectInvalid)$'
    fi
    cd dist; go test -count=1 -v "$MODULE" -run "$pattern";;
  build) cd dist; CGO_ENABLED=0 go build -trimpath -o otelcol-orchestrator .;;
  *) echo 'Usage: build.sh [build|test]' >&2; exit 2;;
esac
