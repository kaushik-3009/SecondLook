"""Render the website's benchmark numbers from scored results.

    python scripts/build_site.py

Reads bench/results/summary.json and bench/results/oracle.json, writes
web/benchmarks.html, and refreshes every `data-metric` value on the other pages,
so the site never drifts from `make bench`.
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

LABELS = {
    "glm": "Second Look · GLM-5.3-Flash",
    "glm-no-verify": "GLM-5.3-Flash, no test execution",
    "glm-no-context": "GLM-5.3-Flash, diff only (no repo context)",
    "glm-v06": "GLM-5.3-Flash, 0.6.0 pipeline (sample)",
    "ernie": "Second Look · ERNIE 5.5 Flash",
    "nemotron": "Second Look · Nemotron 3.5 Super",
    "heuristic": "Naive baseline (comment on the largest change)",
}
ORDER = ["glm", "glm-v06", "glm-no-verify", "glm-no-context", "ernie", "nemotron", "heuristic"]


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


def bar_rows(rows, key, fmt, scale=1.0, invert=False):
    out = []
    vals = [r[key] for _, r in rows if r.get(key) is not None]
    top = max(vals + [scale]) if vals else scale
    for name, r in rows:
        v = r.get(key)
        w = 0 if v is None else 100 * v / top
        cls = "bar base" if name == "heuristic" else ("bar" if name == "glm" else "bar alt")
        out.append(f'<div class="row"><span>{esc(LABELS[name].replace("Second Look · ", ""))}</span>'
                   f'<div class="track"><div class="{cls}" style="width:{w:.1f}%"></div></div><span class="v">{fmt(v)}</span></div>')
    return "\n".join(out)


def main() -> int:
    summary = json.loads((ROOT / "bench/results/summary.json").read_text())
    oracle = json.loads((ROOT / "bench/results/oracle.json").read_text())
    runs = summary["runs"]
    avail = [n for n in ORDER if n in runs]
    main_run = "glm" if "glm" in runs else ("ernie" if "ernie" in runs else avail[0])
    m = runs[main_run]
    tiers = m.get("precision_by_tier", {})
    conf = tiers.get("confirmed", {})
    plaus = tiers.get("plausible", {})
    abl = summary.get("ablations", {})
    ver = abl.get("verification (GLM-5.3-Flash)")
    ctxa = abl.get("repo context (GLM-5.3-Flash)")

    # ---- results table
    trs = []
    for n in avail:
        r = runs[n]
        ci = r.get("recall_ci")
        trs.append(
            f'<tr{" class=\"hl\"" if n == main_run else ""}><td>{esc(LABELS[n])}</td><td class="num">{r["instances"]}</td>'
            f'<td class="num">{pct(r["recall"])}<span class="muted"> {"(" + pct(ci[0]) + "–" + pct(ci[1]) + ")" if ci else ""}</span></td>'
            f'<td class="num">{pct(r["precision_auto"])}</td><td class="num">{num(r["false_comments_per_clean_pr"])}</td>'
            + ('<td class="num">—</td><td class="num">—</td></tr>' if n in ("glm-no-verify", "heuristic") else
               f'<td class="num">{r["latency_p50"]:.0f}s</td><td class="num">{money(r["cost_per_pr"])}</td></tr>'))

    plot = [(n, runs[n]) for n in avail if n in ("glm", "glm-no-verify", "ernie", "nemotron", "heuristic")]
    lang_rows = "".join(
        f'<tr><td>{esc({"go": "Go", "js": "JavaScript / TS", "python": "Python"}.get(k, k))}</td><td class="num">{v["n"]}</td>'
        f'<td class="num">{pct(v["recall"])}</td><td class="num">{pct(v["precision_auto"])}</td>'
        f'<td class="num">{num(v["false_comments_per_clean_pr"])}</td></tr>'
        for k, v in sorted(m.get("by_language", {}).items()))
    orc = "".join(
        f'<tr{" class=\"hl\"" if k == "all" else ""}><td>{esc({"go": "Go", "js": "JavaScript / TS", "python": "Python", "all": "All"}[k])}</td>'
        f'<td class="num">{v["n"]}</td><td class="num">{v["discriminating"]} · {pct(v["discriminating_rate"])}</td></tr>'
        for k, v in oracle.items() if isinstance(v, dict) and k in ("go", "js", "python", "all"))

    def delta_card(title, d, note):
        if not d:
            return ""
        a, b = d["precision_auto"], d["false_comments_per_clean_pr"]
        return f'''<div class="card"><p class="eyebrow">{esc(title)}</p>
<div class="vs"><div><span class="big ok">{pct(a["a"])}</span><span>precision with it</span></div>
<div><span class="big meh">{pct(a["b"])}</span><span>precision without it</span></div></div>
<p class="note">False comments per clean pull request: {num(b["a"])} with, {num(b["b"])} without. Recall: {pct(d["recall"]["a"])} with, {pct(d["recall"]["b"])} without. Paired on the same {d["shared_instances"]} pull requests. {esc(note)}</p></div>'''

    v06 = abl.get("0.6.0 pipeline vs 0.5.0 (GLM-5.3-Flash)")
    v06_card = ""
    if v06:
        pa, fa = v06["precision_auto"], v06["false_comments_per_clean_pr"]
        v06_card = f'''<div class="card"><p class="eyebrow">0.6.0 against 0.5.0</p>
<div class="vs"><div><span class="big ok">{pct(pa["a"])}</span><span>precision, 0.6.0</span></div>
<div><span class="big meh">{pct(pa["b"])}</span><span>precision, 0.5.0</span></div></div>
<p class="note">Same model, same {v06["shared_instances"]} pull requests. False comments per clean pull request: {num(fa["a"])} vs {num(fa["b"])}. Bugs found: {pct(v06["recall"]["a"])} vs {pct(v06["recall"]["b"])}. Cost per pull request: {money(v06["cost_per_pr"]["a"])} vs {money(v06["cost_per_pr"]["b"])}. A small sample, so read it as a direction, not a precise gain.</p></div>'''
    ev_card = ""
    evp = ROOT / "bench" / "results" / f"evidence-{main_run}.json"
    if evp.exists():
        es = json.loads(evp.read_text())["summary"]
        ev_card = f'''<div class="card"><p class="eyebrow">Replaying the stored tests</p>
<div class="vs"><div><span class="big ok">{es["fixes_passed"]} of {es["fixes_checked"]}</span><span>suggested fixes made the failing test pass</span></div>
<div><span class="big meh">{es["refuted_missed_code"]} of {es["coverage_known"]}</span><span>"refuting" tests never ran the suspected lines</span></div></div>
<p class="note">No model calls: the main run's own tests, rerun in the sandbox. Since 0.6.0 a fix that doesn't pass is not offered, and a test that never reaches the code no longer drops a suspicion.</p></div>'''

    policy_card = ""
    ph = ROOT / "bench" / "results" / f"policy-holdout-{main_run}.json"
    if ph.exists():
        h = json.loads(ph.read_text())
        a, b = h["v0.4"], h["v0.5"]
        policy_card = f'''<div class="card"><p class="eyebrow">What we changed after measuring</p>
<p class="muted">A passing test turned out to be weak evidence, and a skeptical second opinion vetoed real bugs. Since v0.5.0, proven bugs are posted, refuted ones dropped, and bugs that can't be executed are posted only when the model is at least {int(h["threshold"] * 100)}% sure.</p>
<div class="vs"><div><span class="big ok">{pct(b["precision_auto"])}</span><span>precision, new policy</span></div>
<div><span class="big meh">{pct(a["precision_auto"])}</span><span>precision, previous policy</span></div></div>
<p class="note">On pull requests held out from tuning: false comments per clean PR {num(b["false_comments_per_clean_pr"])} vs {num(a["false_comments_per_clean_pr"])}; bugs found {pct(b["recall"])} vs {pct(a["recall"])}. Replayed on the same recorded suspicions.</p></div>'''

    tiers_m = m.get("precision_by_tier", {})
    n_lab = m.get("labeled_unmatched") or 0
    n_real = sum(t.get("labeled_real", 0) for t in tiers_m.values())
    label_text = ""
    if n_lab:
        label_text = (f"Beyond the known fix: an AI reviewer (not a human) checked {n_lab} of the {m['unmatched_posted']} comments "
                      f"that missed it against the real source and judged {n_real} to be genuine problems. Counting those, "
                      f"an estimated {pct(m['precision_est'])} of comments point at a real issue. This estimate is not part of "
                      "the headline numbers.")
    label_card = f'<p class="note" style="margin-top:12px">{esc(label_text)}</p>' if label_text else ""

    page = (WEB / "_benchmarks.tmpl.html").read_text()
    repl = {
        "MAIN_LABEL": esc(LABELS[main_run].replace("Second Look · ", "")),
        "MAIN_N": str(m["instances"]),
        "MAIN_RECALL": pct(m["recall"]),
        "MAIN_PREC": pct(m["precision_auto"]),
        "MAIN_FP": num(m["false_comments_per_clean_pr"]),
        "MAIN_COST": money(m["cost_per_pr"]),
        "MAIN_LAT": f'{m["latency_p50"]:.0f}s',
        "LABEL_NOTE": label_card,
        "TABLE": "\n".join(trs),
        "BARS_RECALL": bar_rows(plot, "recall", pct),
        "BARS_PREC": bar_rows(plot, "precision_auto", pct),
        "BARS_FP": bar_rows(plot, "false_comments_per_clean_pr", lambda v: num(v)),
        "CONF_P": pct(conf.get("precision")), "CONF_N": f'{conf.get("correct", 0)} of {conf.get("posted", 0)}',
        "PLAUS_P": pct(plaus.get("precision")), "PLAUS_N": f'{plaus.get("correct", 0)} of {plaus.get("posted", 0)}',
        "VERIFY_CARD": delta_card("With vs without test execution", ver, "Without execution, a suspicion is posted when the model is at least 60% confident."),
        "POLICY_CARD": policy_card,
        "V06_CARD": v06_card,
        "EVIDENCE_CARD": ev_card,
        "CONTEXT_CARD": delta_card("With vs without repository context", ctxa, "Without context, the model sees only the diff."),
        "LANG_ROWS": lang_rows,
        "ORACLE_ROWS": orc,
        "ORACLE_ALL": pct(oracle["all"]["discriminating_rate"]),
    }
    for k, v in repl.items():
        page = page.replace("{{" + k + "}}", v)
    (WEB / "benchmarks.html").write_text(page)

    # ---- headline metrics on the other pages
    from secondlook import __version__

    metrics = {
        "confirmed_precision": pct(conf.get("precision")) if conf.get("posted") else None,
        "fp_clean": num(m["false_comments_per_clean_pr"]), "fp_clean2": num(m["false_comments_per_clean_pr"]),
        "precision": pct(m["precision_auto"]),
        "cost_pr": money(m["cost_per_pr"]), "cost_pr2": f"≈ {money(m['cost_per_pr'])} / PR",
        "cost_pr3": money(m["cost_per_pr"]), "version": __version__,
        "confirmed_precision2": pct(conf.get("precision")) if conf.get("posted") else None,
        "plausible_precision": pct(plaus.get("precision")) if plaus.get("posted") else None,
    }
    base = runs.get("heuristic", {})
    widths = {
        "precision_w": (m["precision_auto"] or 0) * 100,
        "fp_w": 100 * (m["false_comments_per_clean_pr"] or 0) / max(base.get("false_comments_per_clean_pr") or 1, m["false_comments_per_clean_pr"] or 0, 1e-9),
    }
    for f in ("index.html", "docs.html", "changelog.html", "benchmarks.html", "pricing.html"):
        p = WEB / f
        t = p.read_text()
        for k, v in metrics.items():
            if v is not None:
                t = re.sub(rf'(data-metric="{k}">)[^<]*(<)', rf"\g<1>{v}\g<2>", t)
        for k, w in widths.items():
            t = re.sub(rf'(data-wmetric="{k}" style="width:)[^%]*(%)', rf"\g<1>{w:.1f}\g<2>", t)
        p.write_text(t)
    # ---- README results table
    md = ["| Reviewer | PRs | Precision | False comments / clean PR | Bugs found | Cost / PR |", "|---|---:|---:|---:|---:|---:|"]
    for n in avail:
        r = runs[n]
        name = LABELS[n].replace("Second Look · ", "")
        if n == main_run:
            name = f"**{name}**"
        md.append(f'| {name} | {r["instances"]} | {pct(r["precision_auto"])} | {num(r["false_comments_per_clean_pr"])} | '
                  f'{pct(r["recall"])} | {money(r["cost_per_pr"])} |')
    if conf.get("posted"):
        md += ["", f"Comments confirmed by a failing test were **{pct(conf.get('precision'))}** precise, versus "
                   f"{pct(plaus.get('precision'))} for those that could only be reasoned about. Precision is a lower bound: "
                   "a comment counts as correct only when it lands within three lines of the known fix."]
        if v06:
            md += ["", f"The 0.6.0 pipeline was run on a {v06['shared_instances']}-PR sample; on those same pull requests "
                       f"0.5.0 had {pct(v06['precision_auto']['b'])} precision and {num(v06['false_comments_per_clean_pr']['b'])} "
                       f"false comments per clean PR, against {pct(v06['precision_auto']['a'])} and "
                       f"{num(v06['false_comments_per_clean_pr']['a'])} for 0.6.0, with the same share of bugs found."]
        nv = runs.get(f"{main_run}-no-verify")
        if nv and nv.get("false_comments_per_clean_pr") is not None:
            md += ["", f"Running tests is a trade: without it the same model posts more and finds more bugs "
                       f"({pct(nv['recall'])} vs {pct(m['recall'])}) at similar precision, but also comments on more clean "
                       f"pull requests ({num(nv['false_comments_per_clean_pr'])} vs {num(m['false_comments_per_clean_pr'])} "
                       "false comments each). With tests, a comment that's posted comes with its proof, and "
                       "`min_tier: confirmed` posts only those."]
    readme = ROOT / "README.md"
    t = readme.read_text()
    t = re.sub(r"(<!-- bench:start -->\n).*?(<!-- bench:end -->)", lambda mm: mm.group(1) + "\n".join(md) + "\n" + mm.group(2), t, flags=re.S)
    readme.write_text(t)
    print(f"built benchmarks.html from run '{main_run}' ({m['instances']} PRs); metrics: {metrics}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
