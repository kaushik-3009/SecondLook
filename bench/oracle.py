"""Oracle check: run each bug instance's *real* regression test (the test the
upstream fix added, `hidden_test_patch`) in the sandbox against HEAD (buggy)
and BASE (fixed).

Why: it validates the benchmark and the sandbox independently of any LLM.
  - "discriminating" instances (fails on HEAD, passes on BASE) are bugs that
    execution *can* confirm with the repo's own tooling, offline. The share of
    these is an upper bound on what the verification stage could ever confirm.
  - It exercises dependency setup + offline execution for every language.

    python -m bench.oracle --jobs 4                # all bug instances with a hidden test
    python -m bench.oracle --languages python --sample 30
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bench import common  # noqa: E402
from secondlook import diff as diffmod  # noqa: E402
from secondlook.pipeline.verify import classify  # noqa: E402
from secondlook.sandbox import Sandbox  # noqa: E402

log = logging.getLogger("bench.oracle")


def js_runner(repo: str) -> str:
    try:
        pkg = json.loads((Path(repo) / "package.json").read_text())
    except (OSError, ValueError):
        return ""
    deps = {**pkg.get("devDependencies", {}), **pkg.get("dependencies", {})}
    for name, cmd in (("vitest", "npx vitest run"), ("jest", "npx jest"), ("ava", "npx ava"), ("mocha", "npx mocha"),
                      ("tap", "npx tap"), ("xo", "")):
        if name in deps and cmd:
            return cmd
    return ""


def touched_tests(patch: str, rx: str) -> list[str]:
    """Names of test functions the fix added or modified: from added `def`/`func`
    lines and from hunk headers (git prints the enclosing function there)."""
    names = set()
    for line in patch.splitlines():
        if line.startswith("+") or line.startswith("@@"):
            names.update(re.findall(rx, line))
    return sorted(names)


def test_command(inst: dict, repo: str) -> str | None:
    patch = inst["hidden_test_patch"]
    files = [f.path for f in diffmod.parse(patch) if f.path and not f.deleted]
    lang = inst["language"]
    if lang == "python":
        py = [f for f in files if f.endswith(".py") and "conftest" not in f]
        names = touched_tests(patch, r"def (test_\w+)\s*\(")
        sel = f" -k {shlex.quote(' or '.join(names))}" if names else ""
        return f"python -m pytest -q -p no:cacheprovider {' '.join(py)}{sel}" if py else None
    if lang == "go":
        dirs = sorted({"./" + (os.path.dirname(f) or ".") for f in files if f.endswith("_test.go")})
        names = touched_tests(patch, r"func (Test\w+)\s*\(")
        sel = f" -run {shlex.quote('^(' + '|'.join(names) + ')$')}" if names else ""
        return (f"go test -count=1{sel} {' '.join(d + '/' if d != './.' else './' for d in dirs)}") if dirs else None
    runner = js_runner(repo)
    js = [f for f in files if re.search(r"\.[cm]?[jt]sx?$", f)]
    if runner and js:
        return f"{runner} {' '.join(js)}"
    return "npm test --silent"


def check(inst: dict, sandbox: Sandbox, env_cache: str) -> dict:
    work = str(common.cache_root() / "bench-work" / "_oracle" / inst["id"])
    t0 = time.monotonic()
    rec = {"id": inst["id"], "language": inst["language"], "repo": inst["repo"]}
    try:
        head, base = common.materialize(inst, work)
        prep = sandbox.prepare(head, inst["language"], env_cache=env_cache,
                               env={"SL_GO_MODULE": f"github.com/{inst['repo']}"})
        rec["prepare_ok"] = prep.exit_code == 0
        if prep.exit_code != 0:
            rec["prepare_tail"] = prep.output[-800:]
        base = common.make_base(head, base, inst["diff"])
        cmd = test_command(inst, head)
        rec["command"] = cmd
        if not cmd:
            rec["status"] = "no_test_command"
            return rec
        for side, d in (("head", head), ("base", base)):
            p = subprocess.run(["git", "-C", d, "apply", "--whitespace=nowarn", "-"], input=inst["hidden_test_patch"],
                               text=True, capture_output=True)
            if p.returncode != 0:
                rec["status"] = f"patch_failed_{side}"
                rec["error"] = p.stderr[-400:]
                return rec
            r = sandbox.run(d, inst["language"], cmd, {})
            if r.error:
                rec["status"] = "sandbox_error"  # not a result: retried on the next run
                rec["error"] = r.error
                return rec
            rec[f"{side}_class"] = classify(inst["language"], r)
            rec[f"{side}_exit"] = r.exit_code
            rec[f"{side}_tail"] = r.output[-1200:]
        rec["discriminating"] = rec["head_class"] == "fail" and rec["base_class"] == "pass"
        rec["status"] = "ok"
    except Exception as e:  # noqa: BLE001
        rec["status"] = "error"
        rec["error"] = f"{type(e).__name__}: {e}"
    finally:
        rec["seconds"] = round(time.monotonic() - t0, 1)
        shutil.rmtree(work, ignore_errors=True)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--languages", nargs="*")
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--sample", type=int)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--sandbox", default="docker")
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    insts = [i for i in common.select(common.load_instances(), ids=args.ids, languages=args.languages, kinds=["bug"],
                                      sample=args.sample) if i["hidden_test_patch"]]
    out_dir = common.RUNS / "_oracle"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "results.jsonl"
    done = {r["id"]: r for r in common.read_jsonl(path) if r.get("status") == "ok"}
    todo = [i for i in insts if i["id"] not in done]
    sandbox = Sandbox(args.sandbox, timeout=args.timeout)
    if not sandbox.available():
        print(f"sandbox backend {args.sandbox!r} is not available (is the Docker daemon running?)", file=sys.stderr)
        return 2
    env_cache = str(common.cache_root() / "envcache")
    keep = list(done.values())
    path.write_text("".join(json.dumps(r) + "\n" for r in keep))
    with ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = [ex.submit(check, i, sandbox, env_cache) for i in todo]
        for n, f in enumerate(as_completed(futs), 1):
            r = f.result()
            with open(path, "a") as fh:
                fh.write(json.dumps(r) + "\n")
            log.info("[%d/%d] %s %s head=%s base=%s %.0fs", n, len(todo), r["id"], r["status"], r.get("head_class"),
                     r.get("base_class"), r["seconds"])
    rows = [r for r in common.read_jsonl(path) if r["id"] in {i["id"] for i in insts}]
    summary: dict = {"instances": len(rows)}
    for lang in sorted({common._group(r["language"]) for r in rows}) + ["all"]:
        rs = [r for r in rows if lang == "all" or common._group(r["language"]) == lang]
        ok = [r for r in rs if r.get("status") == "ok"]
        summary[lang] = {
            "n": len(rs), "ran": len(ok),
            "discriminating": sum(1 for r in ok if r.get("discriminating")),
            "discriminating_rate": round(sum(1 for r in ok if r.get("discriminating")) / len(rs), 3) if rs else None,
            "head_infra": sum(1 for r in ok if r.get("head_class") == "infra"),
            "head_pass": sum(1 for r in ok if r.get("head_class") == "pass"),
            "base_fail": sum(1 for r in ok if r.get("base_class") != "pass"),
        }
    common.RESULTS.mkdir(parents=True, exist_ok=True)
    (common.RESULTS / "oracle.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
