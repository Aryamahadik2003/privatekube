"""Static checks of everything we ship for the cluster. Nothing here needs Docker or Kind."""

import base64
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from privacyfw.admission import DEFAULT_EXEMPT_NAMESPACES, SUPPORTED_GVK
from privacyfw.cli import build_parser
from privacyfw.manifests import load_documents

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"


def docs(name):
    return list(yaml.safe_load_all((DEPLOY / name).read_text()))


def webhook_template():
    return yaml.safe_load((DEPLOY / "30-validating-webhook.yaml.tmpl").read_text()
                          .replace("__CA_BUNDLE__", "QUJD"))


def test_all_deploy_yaml_parses_and_has_kinds():
    for f in sorted(DEPLOY.rglob("*.yaml")):
        for d in yaml.safe_load_all(f.read_text()):
            assert d is None or {"apiVersion", "kind"} <= set(d), f


def test_webhook_configuration_invariants_from_the_proposal():
    wh = webhook_template()["webhooks"][0]
    assert wh["failurePolicy"] == "Fail"                 # failed analysis rejects
    assert 1 <= wh["timeoutSeconds"] <= 10               # bounded timeout
    assert wh["sideEffects"] == "None" and wh["admissionReviewVersions"] == ["v1"]
    assert wh["namespaceSelector"]["matchLabels"] == {"privacy.example.org/enforce": "true"}
    assert wh["clientConfig"]["service"]["path"] == "/validate"
    for rule in wh["rules"]:  # narrowly scoped: no wildcards, no subresources, no DELETE
        assert rule["operations"] == ["CREATE", "UPDATE"]
        assert "*" not in rule["resources"] + rule["apiGroups"]
        assert not any("/" in r for r in rule["resources"])
        assert rule["scope"] == "Namespaced"


def test_webhook_rules_cover_exactly_the_kinds_the_code_enforces():
    plural_to_kind = {"persistentvolumeclaims": "PersistentVolumeClaim", "pods": "Pod",
                      "services": "Service", "deployments": "Deployment"}
    covered = {
        (g, plural_to_kind[r])
        for rule in webhook_template()["webhooks"][0]["rules"]
        for g in rule["apiGroups"] for r in rule["resources"]
    }
    assert covered == set(SUPPORTED_GVK)


def test_webhook_namespace_cannot_deadlock_itself():
    ns = docs("00-namespace.yaml")[0]
    assert "privacy.example.org/enforce" not in (ns["metadata"].get("labels") or {})
    assert "privacy-firewall" in DEFAULT_EXEMPT_NAMESPACES


def test_rbac_is_read_only_and_minimal():
    role = next(d for d in docs("10-rbac.yaml") if d["kind"] == "ClusterRole")
    for rule in role["rules"]:
        assert set(rule["verbs"]) <= {"get", "list"}
    resources = {r for rule in role["rules"] for r in rule["resources"]}
    assert resources == {"persistentvolumeclaims", "pods", "services", "deployments"}


def test_webhook_deployment_is_hardened_and_consistent_with_the_cli():
    dep = next(d for d in docs("20-webhook.yaml") if d["kind"] == "Deployment")
    pod = dep["spec"]["template"]["spec"]
    c = pod["containers"][0]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert c["securityContext"]["readOnlyRootFilesystem"] is True
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    assert c["readinessProbe"]["httpGet"]["scheme"] == "HTTPS"
    # every flag in the manifest must be a real `pfw serve` option
    args = build_parser().parse_args(c["args"])
    assert args.port == c["ports"][0]["containerPort"] == 8443
    svc = next(d for d in docs("20-webhook.yaml") if d["kind"] == "Service")
    assert svc["metadata"]["name"] == webhook_template()["webhooks"][0]["clientConfig"][
        "service"]["name"]
    assert dep["spec"]["template"]["spec"]["serviceAccountName"] == "pfw-webhook"


def test_dockerfile_runs_as_non_root_and_has_an_entrypoint():
    text = (ROOT / "Dockerfile").read_text()
    assert re.search(r"^USER\s+10001", text, re.M) and 'ENTRYPOINT ["pfw"]' in text
    assert "--tls-cert" in text
    ignored = (ROOT / ".dockerignore").read_text()
    assert ".venv" in ignored and "deploy/certs" in ignored


@pytest.mark.parametrize("script", sorted((ROOT / "scripts").glob("*.sh")), ids=lambda p: p.name)
def test_shell_scripts_are_syntactically_valid_and_executable(script):
    subprocess.run(["bash", "-n", str(script)], check=True)
    assert script.stat().st_mode & 0o111


@pytest.mark.parametrize("runtime,provider", [("docker", ""), ("podman", "podman")])
def test_container_runtime_selection_sets_kind_provider(tmp_path, runtime, provider):
    fake = tmp_path / runtime
    fake.write_text("#!/bin/sh\n[ \"$1\" = info ]\n")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}",
           "PFW_CONTAINER_RUNTIME": runtime}
    env.pop("KIND_EXPERIMENTAL_PROVIDER", None)
    command = (f"source '{ROOT / 'scripts/container_runtime.sh'}'; "
               "pfw_select_container_runtime; "
               "printf '%s %s' \"$PFW_CONTAINER_RUNTIME\" \"${KIND_EXPERIMENTAL_PROVIDER:-}\"")
    result = subprocess.run(["bash", "-c", command], env=env, capture_output=True,
                            text=True, check=True)
    assert result.stdout == f"{runtime} {provider}"


def test_gen_certs_renders_the_webhook_with_a_real_ca_bundle(certs):
    rendered = (certs / "30-validating-webhook.yaml").read_text()
    assert "__CA_BUNDLE__" not in rendered
    bundle = yaml.safe_load(rendered)["webhooks"][0]["clientConfig"]["caBundle"]
    assert base64.b64decode(bundle) == (certs / "ca.crt").read_bytes()
    assert (certs / "tls.key").stat().st_mode & 0o077 == 0  # key not group/world readable


def test_demo_manifests_load_and_use_the_documented_annotations():
    loaded = load_documents([str(DEPLOY / "demo")])
    kinds = {d["kind"] for d in loaded}
    assert {"Namespace", "PersistentVolumeClaim", "Deployment", "Service"} <= kinds
    ns = next(d for d in loaded if d["kind"] == "Namespace")
    assert ns["metadata"]["labels"]["privacy.example.org/enforce"] == "true"


def test_makefile_targets_exist():
    text = (ROOT / "Makefile").read_text()
    for target in ("test", "lint", "eval", "bench", "demo-offline", "certs", "kind-up"):
        assert re.search(rf"^{target}:", text, re.M), target
