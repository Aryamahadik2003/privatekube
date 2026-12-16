#!/usr/bin/env python3
"""Turn results/ into everything the final report needs: LaTeX number macros, tables and figures.

    python scripts/make_report.py            # writes report/generated/* and report/figures/*

Every number printed in report/report.tex comes from here (``\\newcommand`` macros), so the text
cannot drift from the data. Needs matplotlib (``make report`` installs it).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
LIVE = RES / "live"
GEN = ROOT / "report" / "generated"
FIG = ROOT / "report" / "figures"

try:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:  # pragma: no cover
    sys.exit("matplotlib is required: .venv/bin/pip install matplotlib")

plt.rcParams.update({
    "font.family": "serif", "font.size": 8, "axes.titlesize": 8, "axes.labelsize": 8,
    "legend.fontsize": 7, "xtick.labelsize": 7, "ytick.labelsize": 7, "axes.spines.top": False,
    "axes.spines.right": False, "figure.dpi": 200, "savefig.bbox": "tight",
    "savefig.pad_inches": 0.02, "pdf.fonttype": 42,
})
# one validated, colour-blind-safe categorical palette (Okabe-Ito subset)
C = {"blue": "#0072B2", "orange": "#D55E00", "green": "#009E73", "grey": "#6b6b6b",
     "purple": "#CC79A7", "sky": "#56B4E9"}


def load(path: Path) -> Optional[Any]:
    return json.loads(path.read_text()) if path.exists() else None


def tex_escape(text: str) -> str:
    return (text.replace("\\", r"\textbackslash{}").replace("_", r"\_").replace("&", r"\&")
            .replace("%", r"\%").replace("#", r"\#"))


def pct(x: Optional[float], digits: int = 1) -> str:
    return "n/a" if x is None else f"{100 * x:.{digits}f}\\%"


def ms(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}"


numbers: dict[str, str] = {}


def num(name: str, value: Any) -> None:
    if not re.fullmatch(r"[A-Za-z]+", name):
        raise ValueError(name)
    numbers[name] = str(value)


def save_fig(fig: Any, name: str) -> None:
    FIG.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG / f"{name}.pdf")
    plt.close(fig)


# ----------------------------------------------------------------------------- project facts


def project_facts() -> None:
    src_lines = sum(len(p.read_text().splitlines()) for p in (ROOT / "src" / "privacyfw").glob("*.py"))
    test_lines = sum(len(p.read_text().splitlines()) for p in (ROOT / "tests").glob("*.py"))
    num("SrcLines", f"{src_lines:,}".replace(",", "{,}"))
    num("TestLines", f"{test_lines:,}".replace(",", "{,}"))
    out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-o", "addopts="],
                         cwd=ROOT, capture_output=True, text=True,
                         env={"PYTHONPATH": "src", "PATH": "/usr/bin:/bin"})
    num("NTests", sum(1 for line in out.stdout.splitlines() if "::" in line) or "?")
    num("NScen", len(list((ROOT / "scenarios").glob("*.yaml"))))


# ----------------------------------------------------------------------------- RQ1 / RQ3


def rq1() -> None:
    off = load(RES / "eval_summary.json")
    live_full = load(LIVE / "replay_full.json")
    live_base = load(LIVE / "replay_baseline.json")
    if not off:
        return
    f, b, t = off["full_vs_expected"], off["baseline_vs_expected"], off["full_vs_truth"]
    num("NDecOff", f["decisions"])
    num("AccOff", pct(f["accuracy"]))
    num("AccBaseOff", pct(b["accuracy"]))
    num("FnBaseOff", b["fn"])
    num("AccTruth", pct(t["accuracy"]))
    num("PathsOff", f"{f['path_correct']}/{f['path_checked']}")
    num("MsgOff", f"{f['messages_complete']}/{f['messages_checked']}")
    rows = [("Firewall, offline engine", f), ("Baseline, offline engine", b)]
    if live_full:
        lf = live_full["summary"]["metrics_vs_expected"]
        num("NDecLive", lf["decisions"])
        num("AccLive", pct(lf["accuracy"]))
        num("AgreeLive", f"{live_full['summary']['agree_with_offline']}/"
                         f"{live_full['summary']['compared_with_offline']}")
        num("PathsLive", f"{lf['path_correct']}/{lf['path_checked']}")
        num("MsgLive", f"{lf['messages_complete']}/{lf['messages_checked']}")
        num("InfraErrLive", live_full["summary"]["infrastructure_errors"])
        num("AccTruthLive", pct(live_full["summary"]["metrics_vs_truth"]["accuracy"]))
        rows.insert(1, ("Firewall, live Kind cluster", lf))
    if live_base:
        lb = live_base["summary"]["metrics_vs_expected"]
        num("AccBaseLive", pct(lb["accuracy"]))
        num("FnBaseLive", lb["fn"])
        rows.append(("Baseline, live Kind cluster", lb))
    rows.append(("Firewall vs.\\ payload truth", t))
    lines = [r"\begin{tabular}{@{}lrrrrrr@{}}", r"\toprule",
             r"Analyzer & Dec. & Acc. & TP & TN & FP & FN \\", r"\midrule"]
    for label, m in rows:
        lines.append(f"{label} & {m['decisions']} & {pct(m['accuracy'])} & {m['tp']} & {m['tn']} "
                     f"& {m['fp']} & {m['fn']} \\\\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    (GEN / "tab_rq1.tex").write_text("\n".join(lines) + "\n")

    # figure: accuracy bars + the misses by scenario tag
    fig, ax = plt.subplots(figsize=(3.3, 1.7))
    labels, vals, cols = [], [], []
    for label, m in rows[:-1]:
        labels.append(label.replace(", ", "\n").replace("live Kind cluster", "live").replace(
            "offline engine", "offline"))
        vals.append(100 * m["accuracy"])
        cols.append(C["blue"] if label.startswith("Firewall") else C["orange"])
    bars = ax.bar(range(len(vals)), vals, color=cols, width=0.62)
    for bar, v in zip(bars, vals):
        ax.text(bar.get_x() + bar.get_width() / 2, v + 1, f"{v:.1f}%", ha="center", fontsize=7)
    ax.set_xticks(range(len(vals)))
    ax.set_xticklabels(labels, fontsize=6)
    ax.set_ylim(0, 112)
    ax.set_ylabel("decision accuracy (%)")
    save_fig(fig, "rq1_accuracy")


def rq3() -> None:
    off = load(RES / "eval_summary.json")
    if not off:
        return
    e = off["effort"]
    num("OpLinesMean", e["operator_annotation_lines"]["mean"])
    num("DevLinesMean", e["developer_annotation_lines"]["mean"])
    num("PrivLinesMean", e["privacy_lines"]["mean"])
    num("PrivLinesMax", e["privacy_lines"]["max"])
    num("OverheadMean", e["overhead_pct"]["mean"])
    num("DepEntriesMean", e["dependency_entries"]["mean"])
    lines = [r"\begin{tabular}{@{}lrrr@{}}", r"\toprule", r"Metric (per scenario) & mean & median & max \\",
             r"\midrule"]
    for key, label in (("operator_annotation_lines", "operator annotation lines"),
                       ("developer_annotation_lines", "developer annotation lines"),
                       ("dependency_entries", "declared dependency entries"),
                       ("privacy_lines", "all privacy annotation lines"),
                       ("overhead_pct", "overhead (\\% of manifest lines)")):
        d = e[key]
        lines.append(f"{label} & {d['mean']} & {d['median']} & {d['max']} \\\\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    (GEN / "tab_effort.tex").write_text("\n".join(lines) + "\n")


# ----------------------------------------------------------------------------- RQ2


def base_rows(result: dict) -> dict[int, dict]:
    """The base topology (density 2, path 5, 1 source) per service count."""
    return {r["n_services"]: r for r in result["rows"]
            if (r["density"], r["path_len"], r["sources"]) == (2, 5, 1)}


def rq2() -> None:
    final = load(LIVE / "bench_final.json")
    inproc = load(RES / "bench.json")
    variants = {k: load(LIVE / f"bench_{k}.json") for k in
                ("ablation-legacy", "ablation-keepalive-only", "ablation-nodelay-only",
                 "ablation-both")}
    variants["ablation-cpu2"] = final  # the shipped build: both fixes + 2-CPU limit
    if inproc:
        top = max((r for r in inproc["rows"] if r["n_services"] == 100),
                  key=lambda r: r["overhead_p95_ms"])
        num("InprocHundred", ms(top["overhead_p95_ms"], 2))
    if final:
        env = final["environment"]
        num("KubeVersion", env["apiserver"].lstrip("v"))
        num("BenchWarmup", final["settings"]["warmup"])
        num("BenchMeasured", final["settings"]["measured"])
        num("BenchRuns", final["settings"]["runs"])
        num("NBenchConfigs", len(final["rows"]))
        base = base_rows(final)
        for n, word in ((10, "Ten"), (50, "Fifty"), (100, "Hundred")):
            if n in base:
                r = base[n]
                c = r["conditions"]
                num(f"AddedP{word}", ms(r["added_p95_ms"]))
                num(f"AddedMed{word}", ms(r["added_p50_ms"]))
                num(f"NoneP{word}", ms(c["none"]["p95_ms"]))
                num(f"FullP{word}", ms(c["full"]["p95_ms"]))
                num(f"TransportP{word}", ms(r["transport_p95_ms"]))
                num(f"AnalysisP{word}", ms(r["analysis_p95_ms"]))
                w = r.get("webhook_side") or {}
                if w:
                    num(f"ApiReadP{word}", ms(w["api_read_ms"]["p95_ms"]))
                    num(f"WhAnalysisP{word}", ms(w["analysis_ms"]["p95_ms"], 2))
                    num(f"WhTotalP{word}", ms(w["total_ms"]["p95_ms"]))
        worst = max(final["rows"], key=lambda r: r["added_p95_ms"])
        num("WorstAdded", ms(worst["added_p95_ms"]))
        num("WorstServices", worst["n_services"])
        at100 = [r for r in final["rows"] if r["n_services"] == 100]
        if at100:
            w100 = max(at100, key=lambda r: r["added_p95_ms"])
            num("WorstAddedHundred", ms(w100["added_p95_ms"]))
            num("TargetMet", "met" if w100["added_p95_ms"] < 100 else "not met")
        fig_scale(final)
        fig_sweeps(final)
        tab_scale(final)
    if all(variants.values()):
        fig_ablation(variants)
        tab_ablation(variants)


def tab_scale(final: dict) -> None:
    base = base_rows(final)
    lines = [r"\begin{tabular}{@{}rrrrrrrr@{}}", r"\toprule",
             r"Services & none & allow & full & \multicolumn{2}{c}{added} & \multicolumn{2}{c}{webhook-side} \\",
             r" & p95 & p95 & p95 & p50 & p95 & read & analysis \\", r"\midrule"]
    for n in sorted(base):
        r = base[n]
        c = r["conditions"]
        w = r.get("webhook_side") or {}
        read = ms(w["api_read_ms"]["p95_ms"]) if w else "--"
        ana = ms(w["analysis_ms"]["p95_ms"], 2) if w else "--"
        lines.append(f"{n} & {ms(c['none']['p95_ms'])} & {ms(c['allow-only']['p95_ms'])} & "
                     f"{ms(c['full']['p95_ms'])} & {ms(r['added_p50_ms'])} & {ms(r['added_p95_ms'])} "
                     f"& {read} & {ana} \\\\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    (GEN / "tab_rq2_scale.tex").write_text("\n".join(lines) + "\n")


def fig_scale(final: dict) -> None:
    base = base_rows(final)
    ns = sorted(base)
    fig, ax = plt.subplots(figsize=(3.3, 1.9))
    width = 0.24
    xs = range(len(ns))
    for i, (cond, color, label) in enumerate((("none", C["grey"], "no webhook"),
                                               ("allow-only", C["sky"], "allow-only webhook"),
                                               ("full", C["blue"], "full firewall"))):
        p50 = [base[n]["conditions"][cond]["p50_ms"] for n in ns]
        p95 = [base[n]["conditions"][cond]["p95_ms"] for n in ns]
        pos = [x + (i - 1) * width for x in xs]
        ax.bar(pos, p95, width=width, color=color, label=f"{label} (p95)", alpha=0.55)
        ax.bar(pos, p50, width=width, color=color, label=f"{label} (p50)" if i == 2 else None)
    ax.set_xticks(list(xs))
    ax.set_xticklabels([f"{n} services" for n in ns])
    ax.set_ylabel("apiserver round trip (ms)")
    ax.legend(frameon=False, ncol=1, loc="upper left")
    save_fig(fig, "rq2_scale")


def fig_sweeps(final: dict) -> None:
    rows = final["rows"]
    mid = sorted({r["n_services"] for r in rows})[len(sorted({r["n_services"] for r in rows})) // 2]
    base = (2, 5, 1)
    panels = (("density", "density", 0), ("path_len", "chain hops", 1),
              ("sources", "sources", 2))
    fig, axes = plt.subplots(1, 3, figsize=(3.4, 1.55), sharey=True)
    for ax, (key, label, idx) in zip(axes, panels):
        pts = []
        for r in rows:
            if r["n_services"] != mid:
                continue
            others = [(r["density"], r["path_len"], r["sources"])[j] == base[j] for j in range(3) if j != idx]
            if all(others):
                pts.append((r[key], r["added_p95_ms"], r["analysis_p95_ms"]))
        pts.sort()
        ax.plot([p[0] for p in pts], [p[1] for p in pts], "o-", color=C["blue"], ms=3, lw=1,
                label="full - none (p95)")
        ax.plot([p[0] for p in pts], [p[2] for p in pts], "s--", color=C["orange"], ms=3, lw=1,
                label="full - allow-only (p95)")
        ax.set_xlabel(label, fontsize=6)
        ax.set_xticks([p[0] for p in pts])
    axes[0].set_ylabel("ms")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=2, frameon=False, fontsize=6,
               bbox_to_anchor=(0.5, 1.08))
    save_fig(fig, "rq2_sweeps")


ABL = (("ablation-legacy", "as first\nbuilt"),
       ("ablation-keepalive-only", "+ keep-\nalive"),
       ("ablation-nodelay-only", "+ wire fix\nonly"),
       ("ablation-both", "+ both\n(500m CPU)"),
       ("ablation-cpu2", "+ both\n(2 CPU,\nshipped)"))


def fig_ablation(variants: dict[str, dict]) -> None:
    fig, ax = plt.subplots(figsize=(3.3, 1.9))
    sizes = sorted(base_rows(variants["ablation-both"]))
    width = 0.8 / len(sizes)
    fig.set_size_inches(3.4, 1.9)
    colors = [C["grey"], C["sky"], C["blue"]]
    for i, n in enumerate(sizes):
        vals = [base_rows(variants[k])[n]["added_p95_ms"] for k, _ in ABL]
        pos = [j + (i - (len(sizes) - 1) / 2) * width for j in range(len(ABL))]
        ax.bar(pos, vals, width=width, color=colors[i % 3], label=f"{n} services")
        if n == sizes[-1]:
            for p, v in zip(pos, vals):
                ax.text(p, v + 1, f"{v:.0f}", ha="center", fontsize=6)
    ax.set_xticks(range(len(ABL)))
    ax.set_xticklabels([label for _, label in ABL], fontsize=6)
    ax.set_ylabel("added p95 latency (ms)")
    ax.legend(frameon=False, loc="upper right")
    save_fig(fig, "rq2_ablation")


def tab_ablation(variants: dict[str, dict]) -> None:
    sizes = sorted(base_rows(variants["ablation-both"]))
    lines = [r"\begin{tabular}{@{}lrrrrrr@{}}", r"\toprule",
             r"Build & \multicolumn{3}{c}{allow-only p95 (ms)} & \multicolumn{3}{c}{added p95 (ms)} \\",
             " & " + " & ".join(str(n) for n in sizes * 2) + r" \\", r"\midrule"]
    names = {"ablation-legacy": "as first built", "ablation-keepalive-only": "+ keep-alive only",
             "ablation-nodelay-only": "+ wire fix only", "ablation-both": "+ both, 500m CPU",
             "ablation-cpu2": "+ both, 2 CPU (shipped)"}
    for key, _ in ABL:
        br = base_rows(variants[key])
        a = [ms(br[n]["conditions"]["allow-only"]["p95_ms"]) for n in sizes]
        d = [ms(br[n]["added_p95_ms"]) for n in sizes]
        lines.append(f"{names[key]} & " + " & ".join(a + d) + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    (GEN / "tab_ablation.tex").write_text("\n".join(lines) + "\n")
    leg, both = base_rows(variants["ablation-legacy"]), base_rows(variants["ablation-both"])
    top = sizes[-1]
    num("AblLegacy", ms(leg[top]["added_p95_ms"]))
    num("AblBoth", ms(both[top]["added_p95_ms"]))
    num("AblLegacyFloor", ms(leg[top]["conditions"]["allow-only"]["p95_ms"]))
    num("AblBothFloor", ms(both[top]["conditions"]["allow-only"]["p95_ms"]))
    cpu500 = base_rows(variants["ablation-both"])
    num("AblCpuFive", ms(cpu500[top]["added_p95_ms"]))
    num("AblCpuFiveAnalysis", ms(cpu500[top]["analysis_p95_ms"]))
    cpu2 = base_rows(variants["ablation-cpu2"])
    num("AblCpuTwo", ms(cpu2[top]["added_p95_ms"]))
    num("AblCpuTwoAnalysis", ms(cpu2[top]["analysis_p95_ms"]))
    kao, ndo = base_rows(variants["ablation-keepalive-only"]), base_rows(variants["ablation-nodelay-only"])
    num("AblKeepOnly", ms(kao[top]["added_p95_ms"]))
    num("AblNodelayOnly", ms(ndo[top]["added_p95_ms"]))


# ----------------------------------------------------------------------------- race / mock


def race() -> None:
    d, s = load(LIVE / "race_default.json"), load(LIVE / "race_serialize.json")
    if not d:
        return
    ds = d["summary"]
    num("RaceTrials", ds["concurrent_trials"])
    num("RaceDefaultBoth", ds["concurrent_both_admitted"])
    num("RaceSeqTrials", ds["sequential_trials"])
    num("RaceSeqBoth", ds["sequential_both_admitted"])
    rows = [("Concurrent, default", ds["concurrent_trials"], ds["concurrent_both_admitted"],
             ds["concurrent_violation_present"])]
    if s:
        ss = s["summary"]
        num("RaceSerializeBoth", ss["concurrent_both_admitted"])
        rows.append(("Concurrent, \\code{--serialize}", ss["concurrent_trials"],
                     ss["concurrent_both_admitted"], ss["concurrent_violation_present"]))
    rows.append(("Sequential control", ds["sequential_trials"], ds["sequential_both_admitted"],
                 ds["sequential_violation_present"]))
    lines = [r"\begin{tabular}{@{}lrrr@{}}", r"\toprule",
             r"Mode & Trials & Both admitted & Violation after \\", r"\midrule"]
    lines += [f"{a} & {b} & {c} & {e} \\\\" for a, b, c, e in rows]
    lines += [r"\bottomrule", r"\end{tabular}"]
    (GEN / "tab_race.tex").write_text("\n".join(lines) + "\n")


def failclosed() -> None:
    d = load(LIVE / "failclosed.json")
    if d:
        ok = sum(1 for c in d["checks"] if c["ok"])
        num("FailClosedOk", f"{ok}/{len(d['checks'])}")


def mock() -> None:
    m = load(LIVE / "mock.json")
    if not m:
        return
    lines = [r"\footnotesize\setlength{\tabcolsep}{3pt}", r"\begin{tabular}{@{}lcccl@{}}", r"\toprule",
             r"Variant & Audit & Webhook & Records & Outcome \\", r"\midrule"]
    for v in m["variants"]:
        outcome = v["classification"].split(" (")[0]
        lines.append(f"\\texttt{{\\scriptsize {tex_escape(v['name'])}}} & {len(v['audit_violations'])} & "
                     f"{v['firewall_decision']} & {v['actual_records_at_public_service']} & "
                     f"{outcome} \\\\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    (GEN / "tab_mock.tex").write_text("\n".join(lines) + "\n")


def inproc_fig() -> None:
    d = load(RES / "bench.json")
    if not d:
        return
    rows = [r for r in d["rows"] if (r["density"], r["path_len"], r["sources"]) == (2, 5, 1)]
    if len(rows) < 2:
        return
    rows.sort(key=lambda r: r["n_services"])
    fig, ax = plt.subplots(figsize=(3.3, 1.5))
    ax.plot([r["n_services"] for r in rows], [r["overhead_p95_ms"] for r in rows], "o-",
            color=C["blue"], ms=3, lw=1)
    ax.set_xlabel("services in the namespace")
    ax.set_ylabel("analysis p95 (ms)")
    save_fig(fig, "inproc_scale")


def main() -> int:
    GEN.mkdir(parents=True, exist_ok=True)
    FIG.mkdir(parents=True, exist_ok=True)
    project_facts()
    rq1()
    rq3()
    rq2()
    race()
    failclosed()
    mock()
    inproc_fig()
    body = "\n".join(f"\\newcommand{{\\{k}}}{{{v}}}" for k, v in sorted(numbers.items()))
    (GEN / "numbers.tex").write_text("% generated by scripts/make_report.py - do not edit\n" + body + "\n")
    parts = [ROOT / "report" / n for n in ("report_head.tex", "report_body.tex")]
    if all(p.exists() for p in parts):  # report.tex = preamble + body with the RQ2 section spliced in
        rq2_text = (ROOT / "report" / "rq2_section.tex").read_text()
        (ROOT / "report" / "report.tex").write_text(
            parts[0].read_text() + parts[1].read_text().replace("%%RQ2%%", rq2_text))
    print(f"wrote {len(numbers)} macros, tables and figures under {GEN.parent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
