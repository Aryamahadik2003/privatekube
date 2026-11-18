import json
from pathlib import Path

import pytest
import yaml

from privacyfw.cli import build_parser, main

ROOT = Path(__file__).resolve().parents[1]
SAFE = str(ROOT / "deploy/demo/safe")
UNSAFE = str(ROOT / "deploy/demo/unsafe")


def test_check_safe_manifests_pass(capsys):
    assert main(["check", SAFE]) == 0
    out = capsys.readouterr().out
    assert out.count("[ALLOW]") == 5 and "[DENY" not in out


def test_check_unsafe_manifest_is_rejected_with_the_full_path(capsys):
    assert main(["check", SAFE, UNSAFE]) == 1
    out = capsys.readouterr().out
    assert "[DENY ] Service demo/ads" in out
    for hop in ("demo/patients", "demo/db", "demo/backend", "demo/ads"):
        assert hop in out
    assert '"medical" != "advertising"' in out


def test_check_as_developer_cannot_create_annotated_pvc(capsys):
    assert main(["check", "--as", "developer", SAFE]) == 1
    assert "UNAUTHORIZED_METADATA_CHANGE" in capsys.readouterr().out


def test_check_baseline_analyzer_misses_the_transitive_violation(capsys):
    assert main(["check", "--analyzer", "baseline", SAFE, UNSAFE]) == 0


def test_check_skips_unmodelled_kinds(capsys, tmp_path):
    f = tmp_path / "ns.yaml"
    f.write_text("apiVersion: v1\nkind: ConfigMap\nmetadata: {name: c, namespace: demo}\n")
    assert main(["check", str(f)]) == 0
    assert "[SKIP ]" in capsys.readouterr().out


def test_audit_clean_and_dirty(capsys):
    assert main(["audit", SAFE]) == 0
    assert "0 violation(s), 0 issue(s)" in capsys.readouterr().out
    assert main(["audit", SAFE, UNSAFE]) == 1
    assert "PURPOSE_MISMATCH" in capsys.readouterr().out


def test_audit_reports_unresolved_references(capsys, tmp_path):
    f = tmp_path / "d.yaml"
    f.write_text(yaml.safe_dump({
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": "w", "namespace": "demo"},
        "spec": {"template": {"metadata": {"labels": {"app": "w"}}, "spec": {"volumes": [
            {"name": "v", "persistentVolumeClaim": {"claimName": "ghost"}}]}}}}))
    assert main(["audit", str(f)]) == 1
    assert "UNRESOLVED_PVC" in capsys.readouterr().out


def test_graph_mermaid_and_dot(capsys):
    assert main(["graph", SAFE, UNSAFE]) == 0
    mermaid = capsys.readouterr().out
    assert "graph LR" in mermaid and ":::violation" in mermaid and ":::public" in mermaid
    assert main(["graph", SAFE]) == 0
    safe = capsys.readouterr().out
    assert ":::source" in safe and ":::violation" not in safe  # no violation -> no red nodes
    assert main(["graph", "--format", "dot", SAFE]) == 0
    dot = capsys.readouterr().out
    assert dot.startswith("// namespace demo") and "digraph pfw" in dot and "dir=both" in dot


def test_missing_path_returns_exit_code_2(capsys):
    assert main(["check", "/no/such/dir"]) == 2
    assert "no such file" in capsys.readouterr().err


def test_eval_writes_reports_and_dumps_real_manifests(tmp_path, capsys):
    code = main(["eval", "--scenarios", str(ROOT / "scenarios"), "--out", str(tmp_path / "r"),
                 "--dump-manifests", str(tmp_path / "m")])
    assert code == 0
    out = capsys.readouterr().out
    assert "firewall : accuracy 1.000" in out
    summary = json.loads((tmp_path / "r/eval_summary.json").read_text())
    assert summary["full_vs_expected"]["fp"] == 0
    assert "RQ1" in (tmp_path / "r/EVAL_REPORT.md").read_text()
    dumped = list((tmp_path / "m").glob("*.yaml"))
    assert len(dumped) == summary["scenario_count"]
    docs = list(yaml.safe_load_all(dumped[0].read_text()))
    assert docs and all("kind" in d for d in docs)


def test_bench_command_writes_results(tmp_path, capsys):
    assert main(["bench", "--sizes", "10", "--grid", "single", "--warmup", "1",
                 "--measured", "3", "--out", str(tmp_path)]) == 0
    data = json.loads((tmp_path / "bench.json").read_text())
    assert data["rows"][0]["n_services"] == 10
    assert "Benchmark report" in (tmp_path / "BENCH_REPORT.md").read_text()


def test_parser_defaults_and_validation(monkeypatch):
    monkeypatch.delenv("PFW_PORT", raising=False)
    args = build_parser().parse_args(["serve"])
    assert args.port == 8443 and args.mode == "enforce" and args.state == "kube"
    assert args.exempt_namespaces == "kube-system,kube-public,kube-node-lease,privacy-firewall"
    with pytest.raises(SystemExit):
        build_parser().parse_args(["serve", "--mode", "yolo"])
    with pytest.raises(SystemExit):
        build_parser().parse_args([])


# ---------------------------------------------------------------- real `pfw serve` process


def _spawn_server(extra):
    import os
    import subprocess
    import sys
    import threading

    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.Popen(
        [sys.executable, "-m", "privacyfw", "serve", "--host", "127.0.0.1", "--port", "0",
         "--state", "memory", "--seed", SAFE, *extra],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
    )
    watchdog = threading.Timer(30, proc.kill)  # never hang the suite
    watchdog.start()
    line = proc.stdout.readline()
    assert '"event": "listening"' in line, line
    return proc, json.loads(line)["url"], watchdog


def _review(obj):
    from privacyfw import builders as b

    return b.admission_review("CREATE", obj, actor="operator")


@pytest.mark.parametrize("tls", [False, True], ids=["http", "tls"])
def test_serve_process_enforces_policy_and_shuts_down_cleanly_on_sigterm(tls, certs):
    import http.client
    import ssl
    from urllib.parse import urlparse

    from privacyfw import builders as b

    extra = []
    if tls:
        extra = ["--tls-cert", str(certs / "tls.crt"), "--tls-key", str(certs / "tls.key")]
    proc, url, watchdog = _spawn_server(extra)
    try:
        u = urlparse(url)
        assert u.scheme == ("https" if tls else "http")
        if tls:
            ctx = ssl.create_default_context(cafile=str(certs / "ca.crt"))
            conn = http.client.HTTPSConnection("localhost", u.port, context=ctx, timeout=10)
        else:
            conn = http.client.HTTPConnection("127.0.0.1", u.port, timeout=10)

        def ask(obj):
            conn.request("POST", "/validate", json.dumps(_review(obj)),
                         {"Content-Type": "application/json"})
            return json.loads(conn.getresponse().read())["response"]

        # state was seeded from deploy/demo/safe: patients -> db -> backend -> portal(medical)
        bad = b.service("ads", ns="demo", type="LoadBalancer", selects="backend",
                        purpose="advertising")
        resp = ask(bad)
        assert resp["allowed"] is False and "demo/backend" in resp["status"]["message"]
        good = b.service("portal2", ns="demo", type="LoadBalancer", selects="backend",
                         purpose="medical")
        assert ask(good)["allowed"] is True
    finally:
        proc.terminate()
        code = proc.wait(timeout=15)
        watchdog.cancel()
        log = proc.stdout.read()
    assert code == 0
    assert '"event": "admission"' in log and '"allowed": false' in log
