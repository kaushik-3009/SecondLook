"""Build the *diluted* benchmark: each bug PR = reverted fix + an unrelated real change.

Why: in `instances.jsonl` a bug PR's diff is exactly the reverted fix, so "where
is the bug" is answered by the diff itself: a trivial baseline that comments on
the largest hunk reaches ~99% recall (see bench/results/REPORT.md). Real PRs mix
the buggy edit with other work. Here every bug instance gets a *distractor*: the
source changes of a real non-fix commit from the same repo's history before
the fix, touching different files, that applies cleanly on the buggy parent.

    head = P + D          (P = buggy parent of the fix, D = distractor patch)
    base = P + fix_src
    diff(base -> head) = reverse(fix_src) + D

Ground truth is unchanged (D touches other files). Clean instances are copied
as-is. Output: bench/data/instances_diluted.jsonl (instances gain `head_patch`
and `distractor_sha`; the runner applies `head_patch` on top of `head_sha`).

    python -m bench.dilute
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bench import mine  # noqa: E402
from bench.common import DATA, load_instances  # noqa: E402
from secondlook import diff as diffmod  # noqa: E402

OUT = DATA.parent / "instances_diluted.jsonl"
D_LINES = (6, 120)
D_FILES = (1, 3)
LOOKBACK = 800


def repo_cfgs() -> dict[str, mine.RepoCfg]:
    out = {}
    for group, repos in mine.DEFAULT_REPOS.items():
        for name, excl in repos:
            out[name] = mine.RepoCfg(name, group, mine.re.compile(excl) if excl else None)
    return out


def split_blocks(patch: str) -> list[tuple[str, str]]:
    blocks, cur = [], []
    for line in patch.splitlines(keepends=True):
        if line.startswith("diff --git ") and cur:
            blocks.append("".join(cur))
            cur = []
        cur.append(line)
    if cur:
        blocks.append("".join(cur))
    out = []
    for b in blocks:
        fds = diffmod.parse(b)
        out.append((fds[0].path if fds else "", b))
    return out


def combined_ok(repo: Path, parent: str, d: str, combined: str) -> bool:
    with tempfile.TemporaryDirectory(prefix="sldil-") as td:
        env = {"GIT_INDEX_FILE": os.path.join(td, "index")}
        try:
            mine.git(repo, "read-tree", parent, env=env)
            mine.git(repo, "apply", "--cached", input=d.encode(), env=env)
            mine.git(repo, "apply", "--cached", "--check", "-R", input=combined.encode(), env=env)
            return True
        except mine.GitError:
            return False


def dilute(inst: dict, cfg: mine.RepoCfg, seed: int) -> dict | None:
    repo = mine.ensure_repo(inst["repo"], fetch=False)
    fix_files = {f.path for f in diffmod.parse(inst["diff"])}
    # Distractors come from commits made *after* the fix (not ancestors of P),
    # nearest first: their change is not yet in P, so it can be applied forward.
    later = set(mine.gits(repo, "rev-list", "--no-merges", f"{inst['source_sha']}..HEAD").split())
    commits = [c for c in mine.list_commits(repo, "HEAD", 6000) if c.sha in later][::-1][:LOOKBACK]
    rng = random.Random(f"{seed}:{inst['id']}")
    pool = []
    for c in commits:
        if len(c.parents) != 1 or mine.FIX_RE.search(c.message) or mine.EXCLUDE_RE.search(c.message.splitlines()[0] if c.message else ""):
            continue
        src = [f for f in c.files if mine.classify_path(cfg, f.path) == "source" and not f.binary]
        if not (D_FILES[0] <= len(src) <= D_FILES[1]):
            continue
        if {f.path for f in src} & fix_files:
            continue
        n = sum(f.added + f.removed for f in src)
        if D_LINES[0] <= n <= D_LINES[1]:
            pool.append((c, [f.path for f in src]))
    pool.sort(key=lambda x: x[0].sha)
    rng.shuffle(pool)
    for c, paths in pool[:40]:
        d = mine.diff(repo, c.parents[0], c.sha, paths)
        if not d.strip() or not mine.apply_check(repo, inst["parent_sha"], d, reverse=False):
            continue
        blocks = split_blocks(inst["diff"]) + split_blocks(d)
        combined = "".join(b for _, b in sorted(blocks, key=lambda x: x[0]))
        if not combined_ok(repo, inst["parent_sha"], d, combined):
            continue
        new = dict(inst)
        new.update(id=inst["id"] + "-d", diff=combined, head_patch=d, distractor_sha=c.sha,
                   distractor_message=c.message.splitlines()[0][:200], variant="diluted")
        new["stats"] = dict(inst.get("stats", {}), distractor_lines=sum(1 for l in d.splitlines()
                                                                         if l[:1] in "+-" and l[:3] not in ("+++", "---")))
        return new
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=1337)
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    cfgs = repo_cfgs()
    out, dropped = [], []
    for inst in load_instances():
        if inst["kind"] == "clean":
            out.append(dict(inst, variant="diluted"))
            continue
        d = dilute(inst, cfgs[inst["repo"]], args.seed)
        if d is None:
            dropped.append(inst["id"])
            print(f"[dilute] no distractor for {inst['id']}", file=sys.stderr)
        else:
            out.append(d)
    out.sort(key=lambda r: r["id"])
    with open(args.out, "w") as f:
        for r in out:
            f.write(json.dumps(r, sort_keys=False) + "\n")
    print(f"wrote {len(out)} instances ({sum(r['kind'] == 'bug' for r in out)} bug) to {args.out}; "
          f"{len(dropped)} bug instances had no distractor", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
