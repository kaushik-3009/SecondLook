"""Score benchmark runs from committed predictions. No network, no API key.

    python -m bench.score                 # every run in bench/runs/, writes bench/results/
    python -m bench.score full no-verify  # specific runs

Metrics (see docs/EVALUATION.md for definitions):
  recall                 share of bug PRs with >=1 posted comment matching the ground truth
  candidate_recall       same, over all stage-1 candidates (what filtering could at most keep)
  precision_auto         matched posted comments / all posted comments (lower bound: an
                         unmatched comment can still be a real issue)
  precision_est          precision_auto corrected with hand labels on unmatched comments
  false_comments_per_clean_pr   posted comments per clean PR (label-corrected variant too)
  precision by tier      confirmed / plausible / unverified
  latency p50/p95, cost per PR, sandbox seconds
Bootstrap 95% CIs (instance-level resampling) for recall and precision.
"""
from __future__ import annotations

import hashlib
import json
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bench import common  # noqa: E402

TOLERANCE = 3  # lines


def label_key(inst_id: str, c: dict) -> str:
    return f"{inst_id}|{c['path']}|{c['line']}|{hashlib.sha1(c['title'].encode()).hexdigest()[:8]}"


def matches(c: dict, gt: list[dict], tol: int = TOLERANCE) -> bool:
    lo = min(x for x in (c.get("line"), c.get("comment_start_line"), c.get("comment_line")) if x)
    hi = max(x for x in (c.get("end_line"), c.get("comment_line"), c.get("line")) if x)
    for g in gt:
        if g["path"] != c["path"]:
            continue
        if any(lo - tol <= l <= hi + tol for l in g["lines"]):
            return True
    return False


def load_labels() -> dict[str, bool]:
    out = {}
    for r in common.read_jsonl(common.LABELS):
        if r.get("label") in (True, False):
            out[r["key"]] = r["label"]
    return out


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    f, c = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def _bootstrap(units: list, stat, n: int = 1000, seed: int = 0) -> tuple[float, float] | None:
    if not units:
        return None
    rng = random.Random(seed)
    vals = []
    for _ in range(n):
        s = [units[rng.randrange(len(units))] for _ in units]
        v = stat(s)
        if v is not None:
            vals.append(v)
    if not vals:
        return None
    return (round(_pct(vals, 0.025), 4), round(_pct(vals, 0.975), 4))


def score_run(name: str, instances: dict[str, dict], labels: dict[str, bool]) -> dict:
    preds = {r["id"]: r for r in common.read_jsonl(common.RUNS / name / "predictions.jsonl")}
    rows = []  # per-instance unit for bootstrap
    for iid, p in preds.items():
        inst = instances.get(iid)
        if inst is None:
            continue
        gt = inst["ground_truth"]
        posted = p.get("posted", [])
        per = {"id": iid, "kind": inst["kind"], "language": common._group(inst["language"]), "error": bool(p.get("error")),
               "tp": 0, "fp_auto": 0, "unmatched_labeled_true": 0, "unmatched_labeled_false": 0, "unmatched_unlabeled": 0,
               "hit": False, "cand_hit": False, "n_posted": len(posted), "by_tier": {},
               "cost": (p.get("usage") or {}).get("cost_usd") or 0.0,
               "latency": (p.get("timings") or {}).get("total", p.get("wall_seconds", 0.0)) or 0.0,
               "sandbox": p.get("sandbox_seconds") or 0.0}
        for c in posted:
            m = inst["kind"] == "bug" and matches(c, gt)
            t = per["by_tier"].setdefault(c.get("tier", "unverified"), [0, 0, 0, 0])  # ok, posted, labelled real, labelled not real
            t[1] += 1
            if m:
                per["tp"] += 1
                per["hit"] = True
                t[0] += 1
            else:
                per["fp_auto"] += 1
                lab = labels.get(label_key(iid, c))
                if lab is True:
                    per["unmatched_labeled_true"] += 1
                    t[2] += 1
                elif lab is False:
                    per["unmatched_labeled_false"] += 1
                    t[3] += 1
                else:
                    per["unmatched_unlabeled"] += 1
        if inst["kind"] == "bug":
            per["cand_hit"] = any(matches(c, gt) for c in p.get("candidates", []))
        rows.append(per)

    def recall(rs):
        b = [r for r in rs if r["kind"] == "bug"]
        return sum(r["hit"] for r in b) / len(b) if b else None

    def precision_auto(rs):
        n = sum(r["n_posted"] for r in rs)
        return sum(r["tp"] for r in rs) / n if n else None

    def precision_est(rs):
        n = sum(r["n_posted"] for r in rs)
        if not n:
            return None
        good = sum(r["tp"] for r in rs)
        for kind in ("bug", "clean"):  # the label sample is stratified by PR kind, so extrapolate per stratum
            ks = [r for r in rs if r["kind"] == kind]
            lt = sum(r["unmatched_labeled_true"] for r in ks)
            lf = sum(r["unmatched_labeled_false"] for r in ks)
            un = sum(r["unmatched_unlabeled"] for r in ks)
            rate = lt / (lt + lf) if lt + lf else 0.0  # conservative: no labels -> assume unmatched are wrong
            good += lt + rate * un
        return good / n

    bugs = [r for r in rows if r["kind"] == "bug"]
    clean = [r for r in rows if r["kind"] == "clean"]
    tiers: dict[str, list[int]] = {}
    for r in rows:
        for t, vals in r["by_tier"].items():
            agg = tiers.setdefault(t, [0, 0, 0, 0])
            for i, v in enumerate(vals):
                agg[i] += v
    lat = [r["latency"] for r in rows if not r["error"]]
    cost = [r["cost"] for r in rows if not r["error"]]
    labeled_clean_true = sum(r["unmatched_labeled_true"] for r in clean)
    m = {
        "instances": len(rows), "bug_prs": len(bugs), "clean_prs": len(clean), "errors": sum(r["error"] for r in rows),
        "recall": recall(rows), "recall_ci": _bootstrap(rows, recall),
        "candidate_recall": (sum(r["cand_hit"] for r in bugs) / len(bugs)) if bugs else None,
        "precision_auto": precision_auto(rows), "precision_auto_ci": _bootstrap(rows, precision_auto),
        "precision_est": precision_est(rows),
        "posted_total": sum(r["n_posted"] for r in rows),
        "posted_on_bug_prs": sum(r["n_posted"] for r in bugs),
        "unmatched_posted": sum(r["fp_auto"] for r in rows),
        "labeled_unmatched": sum(r["unmatched_labeled_true"] + r["unmatched_labeled_false"] for r in rows),
        "false_comments_per_clean_pr": (sum(r["n_posted"] for r in clean) / len(clean)) if clean else None,
        "false_comments_per_clean_pr_labeled": ((sum(r["n_posted"] for r in clean) - labeled_clean_true) / len(clean)) if clean else None,
        "clean_prs_with_any_comment": (sum(1 for r in clean if r["n_posted"]) / len(clean)) if clean else None,
        # Ground truth only (within ±3 lines of the known fix); labels are reported separately.
        "precision_by_tier": {t: {"correct": ok, "posted": n, "precision": round(ok / n, 4) if n else None,
                                  "labeled_real": lt, "labeled_not_real": lf}
                              for t, (ok, n, lt, lf) in sorted(tiers.items())},
        "latency_p50": _pct(lat, 0.5) or 0.0, "latency_p95": _pct(lat, 0.95) or 0.0,
        "cost_per_pr": statistics.mean(cost) if cost else 0.0, "cost_p95": _pct(cost, 0.95) or 0.0,
        "cost_total": sum(cost),
        "sandbox_seconds_avg": statistics.mean([r["sandbox"] for r in rows]) if rows else 0.0,
        "by_language": {},
    }
    for lang in sorted({r["language"] for r in rows}):
        rs = [r for r in rows if r["language"] == lang]
        cl = [r for r in rs if r["kind"] == "clean"]
        m["by_language"][lang] = {
            "recall": recall(rs), "precision_auto": precision_auto(rs),
            "false_comments_per_clean_pr": (sum(r["n_posted"] for r in cl) / len(cl)) if cl else None,
            "n": len(rs),
        }
    cfg_path = common.RUNS / name / "config.json"
    m["config"] = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
    m["config"].pop("instances", None)
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in m.items()}


def paired_delta(a: str, b: str, instances, labels) -> dict | None:
    """Precision/recall difference between two runs on the instances both ran."""
    pa = {r["id"] for r in common.read_jsonl(common.RUNS / a / "predictions.jsonl")}
    pb = {r["id"] for r in common.read_jsonl(common.RUNS / b / "predictions.jsonl")}
    shared = pa & pb
    if not shared:
        return None
    sub = {k: v for k, v in instances.items() if k in shared}
    ma, mb = score_run(a, sub, labels), score_run(b, sub, labels)
    keys = ("recall", "precision_auto", "precision_est", "false_comments_per_clean_pr", "cost_per_pr", "latency_p50")
    return {"runs": [a, b], "shared_instances": len(shared),
            **{k: {"a": ma[k], "b": mb[k], "delta": round(ma[k] - mb[k], 4) if ma[k] is not None and mb[k] is not None else None}
               for k in keys}}


ABLATIONS = [
    ("verification", "full", "no-verify"),
    ("repo context", "full", "no-context"),
    ("model (Opus 5.5 vs Sonnet 5.5)", "full", "sonnet"),
    ("model (ERNIE 5.5 Flash vs Nemotron 3.5 Super, free)", "ernie", "nemotron"),
    ("verification (GLM-5.3-Flash)", "glm", "glm-no-verify"),
    ("repo context (GLM-5.3-Flash)", "glm", "glm-no-context"),
    ("0.6.0 pipeline vs 0.5.0 (GLM-5.3-Flash)", "glm-v06", "glm"),
]


def fmt(v, pct=False, money=False):
    if v is None:
        return "—"
    if pct:
        return f"{v*100:.1f}%"
    if money:
        return f"${v:.3f}"
    return f"{v:.2f}" if isinstance(v, float) else str(v)


def report(results: dict, deltas: dict) -> str:
    lines = ["# Benchmark results", "",
             "Generated by `python -m bench.score` from committed predictions in `bench/runs/`.", "",
             "| Run | PRs | Recall | 95% CI | Cand. recall | Precision (auto) | Precision (est.) | False comments / clean PR | p50 / p95 latency | Cost / PR |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for name, m in results.items():
        ci = m.get("recall_ci")
        lines.append(f"| {name} | {m['instances']} | {fmt(m['recall'], pct=True)} | "
                     f"{fmt(ci[0], pct=True) + '–' + fmt(ci[1], pct=True) if ci else '—'} | {fmt(m['candidate_recall'], pct=True)} | "
                     f"{fmt(m['precision_auto'], pct=True)} | {fmt(m['precision_est'], pct=True)} | "
                     f"{fmt(m['false_comments_per_clean_pr'])} | {m['latency_p50']:.0f}s / {m['latency_p95']:.0f}s | "
                     f"{fmt(m['cost_per_pr'], money=True)} |")
    lines += ["", "## Precision by verification tier", "", "| Run | Tier | Posted | Correct | Precision |", "|---|---|---|---|---|"]
    for name, m in results.items():
        for t, d in m["precision_by_tier"].items():
            lines.append(f"| {name} | {t} | {d['posted']} | {d['correct']} | {fmt(d['precision'], pct=True)} |")
    lines += ["", "## By language", "", "| Run | Language | PRs | Recall | Precision (auto) | False comments / clean PR |", "|---|---|---|---|---|---|"]
    for name, m in results.items():
        for lang, d in m["by_language"].items():
            lines.append(f"| {name} | {lang} | {d['n']} | {fmt(d['recall'], pct=True)} | {fmt(d['precision_auto'], pct=True)} | {fmt(d['false_comments_per_clean_pr'])} |")
    if deltas:
        lines += ["", "## Ablations (paired, same instances)", "",
                  "| Ablation | Runs | PRs | Δ Recall | Δ Precision (auto) | Δ False comments / clean PR | Δ Cost / PR |", "|---|---|---|---|---|---|---|"]
        for label, d in deltas.items():
            lines.append(f"| {label} | {d['runs'][0]} vs {d['runs'][1]} | {d['shared_instances']} | "
                         f"{fmt(d['recall']['delta'], pct=True)} | {fmt(d['precision_auto']['delta'], pct=True)} | "
                         f"{fmt(d['false_comments_per_clean_pr']['delta'])} | {fmt(d['cost_per_pr']['delta'], money=True)} |")
    lines += ["", "Precision (auto) counts a posted comment as correct only if it lands within ±3 lines of the "
              "ground-truth fix; it is a lower bound. Precision (est.) adds hand labels from "
              "`bench/labels/labels.jsonl` for unmatched comments (`python -m bench.label`); unlabeled unmatched "
              "comments are extrapolated at the labeled rate (0 if nothing is labeled)."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if argv:
        names = list(argv)
    elif common.RUNS.exists():
        names = sorted(p.name for p in common.RUNS.iterdir() if (p / "predictions.jsonl").exists())
    else:
        names = []
    datasets = {ds: {i["id"]: i for i in common.load_instances(ds)} for ds in common.DATASETS
                if common.DATASETS[ds].exists()}
    labels = load_labels()
    results = {}
    for n in names:
        results[n] = score_run(n, datasets[common.run_dataset(n)], labels)
        results[n]["dataset"] = common.run_dataset(n)
    deltas = {}
    for label, a, b in ABLATIONS:
        if a in results and b in results and results[a]["dataset"] == results[b]["dataset"]:
            d = paired_delta(a, b, datasets[results[a]["dataset"]], labels)
            if d:
                deltas[label] = d
    common.RESULTS.mkdir(parents=True, exist_ok=True)
    for n, m in results.items():
        (common.RESULTS / f"{n}.json").write_text(json.dumps(m, indent=1))
    (common.RESULTS / "summary.json").write_text(json.dumps({"runs": results, "ablations": deltas}, indent=1))
    rep = report(results, deltas)
    (common.RESULTS / "REPORT.md").write_text(rep)
    print(rep)
    return 0


if __name__ == "__main__":
    sys.exit(main())
