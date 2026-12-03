"""Render the website's benchmark numbers from scored results.

    python scripts/build_site.py

Reads bench/results/summary.json, writes web/benchmarks.html from
web/_benchmarks.tmpl.html, refreshes every `data-metric` value on the other pages,
and rewrites the README results block, so the site never drifts from `make bench`.

The site shows one reviewer, the current version (CURRENT_RUN), compared on the
same pull requests with the previous version and a simple baseline. The larger
run of the previous version (LARGE_RUN) is mentioned separately. Every other
experiment lives in bench/results/REPORT.md.
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
sys.path.insert(0, str(ROOT))

CURRENT_RUN, CURRENT_VERSION = "glm-v06", "0.6.0"
PREVIOUS_RUN, PREVIOUS_VERSION = "glm", "0.5.0"
LARGE_RUN = "glm"            # the previous version, on every pull request in the benchmark
BASELINE_RUN = "heuristic"   # always comments on the biggest change
MODEL_NAME = "GLM-5.3-Flash"  # the model the published runs used; cost figures are for this model only


def pct(v, nd=0):
    return "—" if v is None else f"{v * 100:.{nd}f}%"


def num(v, nd=2):
    return "—" if v is None else f"{v:.{nd}f}"


def money(v):
    if v is None:
        return "—"
    return "free" if v == 0 else (f"${v:.4f}" if v < 0.01 else f"${v:.3f}")


def esc(s):
    return html.escape(str(s))


def _same_prs(summary: dict) -> dict[str, dict]:
    """Score the previous version and the baseline on exactly the current run's pull requests."""
    from bench import common
    from bench.score import score_run

    runs_dir = ROOT / "bench" / "runs"
    ids = {json.loads(l)["id"] for l in (runs_dir / CURRENT_RUN / "predictions.jsonl").read_text().splitlines() if l.strip()}
    insts = {i["id"]: i for i in common.load_instances(common.run_dataset(CURRENT_RUN)) if i["id"] in ids}
    out = {CURRENT_RUN: summary["runs"][CURRENT_RUN]}
    for n in (PREVIOUS_RUN, BASELINE_RUN):
        if (runs_dir / n / "predictions.jsonl").exists():
            out[n] = score_run(n, insts, {})
    return out


def main() -> int:
    summary = json.loads((ROOT / "bench/results/summary.json").read_text())
    runs = summary["runs"]
    try:
        same = _same_prs(summary)
    except (FileNotFoundError, KeyError):  # e.g. a checkout without the run files
        same = {n: runs[n] for n in (CURRENT_RUN, PREVIOUS_RUN, BASELINE_RUN) if n in runs}
    cur = same[CURRENT_RUN]
    prev, base = same.get(PREVIOUS_RUN, {}), same.get(BASELINE_RUN, {})
    big = runs.get(LARGE_RUN, {})
    tiers = cur.get("precision_by_tier", {})
    conf, plaus = tiers.get("confirmed", {}), tiers.get("plausible", {})

    names = {CURRENT_RUN: f"Second Look {CURRENT_VERSION}", PREVIOUS_RUN: f"Second Look {PREVIOUS_VERSION} (previous version)",
             BASELINE_RUN: "Simple baseline: always comments on the biggest change"}
    rows = []
    for n, r in ((CURRENT_RUN, cur), (PREVIOUS_RUN, prev), (BASELINE_RUN, base)):
        if not r:
            continue
        rows.append(f'<tr{" class=\"hl\"" if n == CURRENT_RUN else ""}><td>{esc(names[n])}</td>'
                    f'<td class="num">{pct(r.get("precision_auto"))}</td><td class="num">{num(r.get("false_comments_per_clean_pr"))}</td>'
                    f'<td class="num">{pct(r.get("recall"))}</td></tr>')

    page = (WEB / "_benchmarks.tmpl.html").read_text()
    repl = {
        "VERSION": CURRENT_VERSION, "N": str(cur["instances"]), "MODEL": esc(MODEL_NAME),
        "BUGS": str(cur.get("bug_prs", "—")), "CLEAN": str(cur.get("clean_prs", "—")),
        "PREC": pct(cur["precision_auto"]), "FP": num(cur["false_comments_per_clean_pr"]),
        "RECALL": pct(cur["recall"]), "COST": money(cur["cost_per_pr"]),
        "TABLE": "\n".join(rows),
        "CONF_P": pct(conf.get("precision")), "CONF_N": f'{conf.get("correct", 0)} of {conf.get("posted", 0)}',
        "PLAUS_P": pct(plaus.get("precision")), "PLAUS_N": f'{plaus.get("correct", 0)} of {plaus.get("posted", 0)}',
        "BIG_VERSION": PREVIOUS_VERSION, "BIG_N": str(big.get("instances", "—")),
        "BIG_PREC": pct(big.get("precision_auto")), "BIG_FP": num(big.get("false_comments_per_clean_pr")),
        "BIG_RECALL": pct(big.get("recall")), "BIG_COST": money(big.get("cost_per_pr")),
    }
    for k, v in repl.items():
        page = page.replace("{{" + k + "}}", v)
    (WEB / "benchmarks.html").write_text(page)

    # ---- headline numbers on the other pages
    from secondlook import __version__

    metrics = {
        "confirmed_precision": pct(conf.get("precision")) if conf.get("posted") else None,
        "confirmed_precision2": pct(conf.get("precision")) if conf.get("posted") else None,
        "plausible_precision": pct(plaus.get("precision")) if plaus.get("posted") else None,
        "fp_clean": num(cur["false_comments_per_clean_pr"]), "fp_clean2": num(cur["false_comments_per_clean_pr"]),
        "precision": pct(cur["precision_auto"]), "recall": pct(cur["recall"]),
        "base_precision": pct(base.get("precision_auto")), "base_fp": num(base.get("false_comments_per_clean_pr")),
        "cost_pr": money(cur["cost_per_pr"]), "cost_pr2": f"≈ {money(cur['cost_per_pr'])} / PR",
        "cost_pr3": money(cur["cost_per_pr"]), "version": __version__, "version_b": CURRENT_VERSION,
        "bench_n": str(cur["instances"]),
    }
    fp_top = max(base.get("false_comments_per_clean_pr") or 0, cur["false_comments_per_clean_pr"] or 0, 1e-9)
    widths = {
        "precision_w": (cur["precision_auto"] or 0) * 100,
        "base_precision_w": (base.get("precision_auto") or 0) * 100,
        "fp_w": 100 * (cur["false_comments_per_clean_pr"] or 0) / fp_top,
        "base_fp_w": 100 * (base.get("false_comments_per_clean_pr") or 0) / fp_top,
    }
    for f in ("index.html", "docs.html", "benchmarks.html"):
        p = WEB / f
        t = p.read_text()
        for k, v in metrics.items():
            if v is not None:
                t = re.sub(rf'(data-metric="{k}">)[^<]*(<)', rf"\g<1>{v}\g<2>", t)
        for k, w in widths.items():
            t = re.sub(rf'(data-wmetric="{k}" style="width:)[^%]*(%)', rf"\g<1>{w:.1f}\g<2>", t)
        p.write_text(t)

    # ---- README results block
    md = [f"Version {CURRENT_VERSION} on {cur['instances']} real pull requests, next to the previous version and a simple "
          "baseline on the same pull requests:", "",
          "| Reviewer | Comments that point at the real bug | Comments per clean pull request | Bugs found |",
          "|---|---:|---:|---:|"]
    for n, r in ((CURRENT_RUN, cur), (PREVIOUS_RUN, prev), (BASELINE_RUN, base)):
        if r:
            label = f"**{names[n]}**" if n == CURRENT_RUN else names[n]
            md.append(f"| {label} | {pct(r.get('precision_auto'))} | {num(r.get('false_comments_per_clean_pr'))} | {pct(r.get('recall'))} |")
    if conf.get("posted"):
        md += ["", f"When a failing test proved the bug, Second Look was right **{pct(conf.get('precision'))}** of the time "
                   f"({conf.get('correct')} of {conf.get('posted')}). A comment counts as right only if it lands within three lines "
                   f"of the fix the project shipped. Reviews used {MODEL_NAME}; model cost was {money(cur['cost_per_pr'])} per pull request."]
    if big:
        md += ["", f"The previous version, {PREVIOUS_VERSION}, was also measured on all {big.get('instances')} pull requests "
                   f"in the benchmark: {pct(big.get('precision_auto'))} of comments pointed at the real bug, "
                   f"{num(big.get('false_comments_per_clean_pr'))} comments per clean pull request, {pct(big.get('recall'))} of bugs found."]
    readme = ROOT / "README.md"
    t = readme.read_text()
    t = re.sub(r"(<!-- bench:start -->\n).*?(<!-- bench:end -->)", lambda mm: mm.group(1) + "\n".join(md) + "\n" + mm.group(2),
               t, flags=re.S)
    readme.write_text(t)
    print(f"built benchmarks.html: {CURRENT_VERSION} on {cur['instances']} PRs; metrics: {metrics}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
