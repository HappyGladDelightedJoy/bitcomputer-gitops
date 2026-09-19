#!/usr/bin/env python3
"""Validate exact rendered Linux configs without Kubernetes/AWS access."""
import argparse
from pathlib import Path
import subprocess
import tempfile

import yaml


ROOT = Path(__file__).resolve().parents[1]


def checked(command):
    subprocess.run(command, cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chart", required=True, help="Upstream Collector chart .tgz or directory")
    parser.add_argument("--gateway-image", required=True, help="Locally built, patched Linux image")
    parser.add_argument("--cluster-image", default="ghcr.io/open-telemetry/opentelemetry-collector-releases/opentelemetry-collector-contrib:0.160.0")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="orchestrator-validate-") as folder:
        folder = Path(folder)
        account = folder / "account"
        account.mkdir()
        ca = yaml.safe_load((ROOT / "platform/observability/rds-ca.yaml").read_text(encoding="utf8"))
        (account / "ca.crt").write_text(ca["data"]["ap-northeast-2-bundle.pem"], encoding="utf8")
        (account / "token").write_text("validation-token", encoding="utf8")
        (account / "namespace").write_text("observability", encoding="utf8")
        for role, image in (("cluster", args.cluster_image), ("gateway", args.gateway_image)):
            output = subprocess.check_output([
                "helm", "template", f"otel-orchestrator-{role}", args.chart, "-n", "observability",
                "-f", str(ROOT / f"envs/prod/observability/orchestrator/{role}-values.yaml")],
                cwd=ROOT, text=True, encoding="utf8")
            docs = [doc for doc in yaml.safe_load_all(output) if doc]
            config = next(doc for doc in docs if doc["kind"] == "ConfigMap")["data"]["relay"]
            relay = folder / f"{role}.yaml"
            relay.write_text(config, encoding="utf8")
            checked(["docker", "run", "--rm", "--network", "none", "--hostname", "validate-only",
                     "-e", "MY_POD_IP=127.0.0.1", "-e", "K8S_NODE_NAME=validate-only",
                     "-e", "KUBERNETES_SERVICE_HOST=127.0.0.1", "-e", "KUBERNETES_SERVICE_PORT=443",
                     "-e", "DD_API_KEY=validation-only", "--tmpfs", "/var/lib/otelcol:rw,uid=10001,gid=10001,mode=0700",
                     "-v", f"{account}:/var/run/secrets/kubernetes.io/serviceaccount:ro",
                     "-v", f"{relay}:/conf/relay.yaml:ro", image, "validate", "--config=/conf/relay.yaml"])
            print(f"PASS: {role} Linux configuration (network disabled)")


if __name__ == "__main__":
    main()
