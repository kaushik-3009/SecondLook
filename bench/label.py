"""Hand-label posted comments that did not match the ground truth.

    python -m bench.label --run full --n 40          # interactive: y / n / s(kip) / q(uit)
    python -m bench.label --export sample.md --run full --n 40   # write a sheet to label offline
    python -m bench.label --import sample.md          # read back `[x] real` / `[x] not real` marks

An unmatched comment is not necessarily wrong: it may flag a different real
issue. Labels are keyed by (instance, path, line, title) so they carry across
runs that produce the same comment, and they feed `precision_est` in bench.score.
Sampling is seeded and stratified over clean vs bug PRs.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bench import common  # noqa: E402
from bench.score import label_key, load_labels, matches  # noqa: E402
from secondlook import diff as diffmod  # noqa: E402


def unmatched(run: str) -> list[tuple[dict, dict]]:
    inst = {i["id"]: i for i in common.load_instances(common.run_dataset(run))}
    out = []
    for p in common.read_jsonl(common.RUNS / run / "predictions.jsonl"):
        i = inst.get(p["id"])
        if not i:
            continue
        for c in p.get("posted", []):
            if not (i["kind"] == "bug" and matches(c, i["ground_truth"])):
                out.append((i, c))
    return out


def sample(run: str, n: int, seed: int = 11) -> list[tuple[dict, dict]]:
    have = load_labels()
    pool = [(i, c) for i, c in unmatched(run) if label_key(i["id"], c) not in have]
    rng = random.Random(seed)
    rng.shuffle(pool)
    clean = [x for x in pool if x[0]["kind"] == "clean"]
    bug = [x for x in pool if x[0]["kind"] == "bug"]
    half = n // 2
    picked = clean[:half] + bug[: n - min(half, len(clean))]
    return picked[:n]


def excerpt(inst: dict, c: dict, ctx: int = 6) -> str:
    for f in diffmod.parse(inst["diff"]):
        if f.path == c["path"]:
            lines = f.annotated().splitlines()
            idx = next((k for k, l in enumerate(lines) if l[:5].strip() == str(c.get("comment_line") or c["line"])), None)
            if idx is None:
                return "\n".join(lines[:40])
            return "\n".join(lines[max(0, idx - ctx * 2): idx + ctx * 2])
    return "(file not in diff)"


def show(inst: dict, c: dict) -> str:
    gt = "; ".join(f"{g['path']}:{g['lines']}" for g in inst["ground_truth"]) or "none (clean PR)"
    return (f"\n{'=' * 78}\n{inst['id']} [{inst['kind']}] {inst['repo']}  ground truth: {gt}\n"
            f"Original commit message (hidden from the reviewer): {inst['source_message'].splitlines()[0][:120]}\n"
            f"--- comment @ {c['path']}:{c.get('comment_line') or c['line']}  [{c.get('tier')}/{c.get('severity')}]\n"
            f"{c['title']}\n{c.get('explanation', '')}\nScenario: {c.get('failing_scenario', '')}\n"
            f"--- diff excerpt\n{excerpt(inst, c)}\n")


def append_label(key: str, label: bool, note: str = "", run: str = "", by: str = "human") -> None:
    common.LABELS.parent.mkdir(parents=True, exist_ok=True)
    with open(common.LABELS, "a") as f:
        f.write(json.dumps({"key": key, "label": label, "note": note, "run": run, "by": by,
                            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", default="full")
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--export")
    ap.add_argument("--import", dest="imp")
    ap.add_argument("--by", default="human", help="who labelled the imported sheet, "human" or "ai"")
    args = ap.parse_args(argv)

    if args.imp:
        text = Path(args.imp).read_text()
        n = 0
        for block in text.split("<!-- key: ")[1:]:
            key = block.split(" -->", 1)[0].strip()
            reason = re.search(r"^Reason:\s*(.+)$", block, re.M)
            note = reason.group(1).strip() if reason else ""
            if re.search(r"^- \[x\]\s*real\b", block, re.I | re.M):
                append_label(key, True, note, run=args.run, by=args.by)
                n += 1
            elif re.search(r"^- \[x\]\s*not real\b", block, re.I | re.M):
                append_label(key, False, note, run=args.run, by=args.by)
                n += 1
        print(f"imported {n} labels")
        return 0

    items = sample(args.run, args.n)
    if args.export:
        out = ["# Label these comments", "", "Mark exactly one box per item: is the comment a real issue a maintainer would want fixed?", ""]
        for inst, c in items:
            out += [f"<!-- key: {label_key(inst['id'], c)} -->", "```", show(inst, c), "```",
                    "- [ ] real", "- [ ] not real", ""]
        Path(args.export).write_text("\n".join(out))
        print(f"wrote {len(items)} items to {args.export}")
        return 0
    for inst, c in items:
        print(show(inst, c))
        ans = input("Real issue? [y/n/s/q] ").strip().lower()
        if ans == "q":
            break
        if ans in ("y", "n"):
            append_label(label_key(inst["id"], c), ans == "y", input("note (optional): "), run=args.run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
