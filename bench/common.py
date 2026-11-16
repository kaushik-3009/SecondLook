"""Shared helpers for the benchmark: loading instances, materialising checkouts."""
from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "instances.jsonl"
RUNS = ROOT / "runs"
RESULTS = ROOT / "results"
LABELS = ROOT / "labels" / "labels.jsonl"
LLM_CACHE = ROOT / "cache"


def cache_root() -> Path:
    return Path(os.environ.get("SECONDLOOK_CACHE") or Path.home() / ".cache" / "secondlook")


DATASETS = {"plain": DATA, "diluted": DATA.parent / "instances_diluted.jsonl"}
DEFAULT_DATASET = "diluted"


def load_instances(path: Path | str = DATA) -> list[dict]:
    if isinstance(path, str):
        path = DATASETS[path]
    with open(path) as f:
        return [json.loads(l) for l in f if l.strip()]


def run_dataset(run: str) -> str:
    cfg = RUNS / run / "config.json"
    if cfg.exists():
        return json.loads(cfg.read_text()).get("dataset", "plain")
    return DEFAULT_DATASET


def select(instances: list[dict], *, ids=None, languages=None, kinds=None, sample: int | None = None,
           seed: int = 7) -> list[dict]:
    out = [i for i in instances
           if (not ids or i["id"] in ids)
           and (not languages or i["language"] in languages or _group(i["language"]) in languages)
           and (not kinds or i["kind"] in kinds)]
    if sample and sample < len(out):
        # Stratified by (language group, kind) so subsets stay representative.
        rng = random.Random(seed)
        strata: dict[tuple, list] = {}
        for i in out:
            strata.setdefault((_group(i["language"]), i["kind"]), []).append(i)
        picked = []
        for key in sorted(strata):
            xs = sorted(strata[key], key=lambda r: r["id"])
            k = max(1, round(sample * len(xs) / len(out)))
            picked += rng.sample(xs, min(k, len(xs)))
        out = sorted(picked, key=lambda r: r["id"])[:sample] if len(picked) > sample else sorted(picked, key=lambda r: r["id"])
    return out


def _group(lang: str) -> str:
    return "js" if lang in ("javascript", "typescript") else lang


def neutral_title(inst: dict) -> str:
    """Bug instances got synthetic titles and clean ones kept real subjects, which
    leaks the label. Every instance gets the same neutral template at run time."""
    from secondlook import diff as diffmod

    paths = [f.path for f in diffmod.parse(inst["diff"]) if f.path]
    names = sorted({os.path.basename(p) for p in paths})
    return "Update " + ", ".join(names[:3]) + (" and others" if len(names) > 3 else "")


def _git(*args: str, cwd: str | None = None, input: str | None = None) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, input=input)
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr[-600:]}")
    return p.stdout


def repo_cache(inst: dict) -> str:
    path = cache_root() / "repos" / inst["repo"].replace("/", "__")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        _git("clone", "-q", "--bare", inst["repo_url"], str(path))
    try:
        _git("-C", str(path), "cat-file", "-e", f"{inst['head_sha']}^{{commit}}")
    except RuntimeError:
        _git("-C", str(path), "fetch", "-q", inst["repo_url"], inst["head_sha"])
    return str(path)


def materialize(inst: dict, workdir: str) -> tuple[str, str]:
    """Create head and base trees for an instance. Returns (head_dir, base_dir).
    base = head with the PR diff reverse-applied (see bench/README_MINING.md)."""
    mirror = repo_cache(inst)
    head = os.path.join(workdir, "head")
    if os.path.exists(workdir):
        shutil.rmtree(workdir)
    os.makedirs(workdir)
    _git("clone", "-q", "--shared", "--no-checkout", mirror, head)
    _git("-C", head, "checkout", "-q", "--detach", inst["head_sha"])
    _git("-C", head, "remote", "remove", "origin")
    if inst.get("head_patch"):
        # Diluted instance: head is a synthetic tree = head_sha + distractor change.
        _git("-C", head, "apply", "--whitespace=nowarn", "--index", "-", input=inst["head_patch"])
        _git("-C", head, "-c", "user.name=bench", "-c", "user.email=bench@localhost", "commit", "-q",
             "--no-verify", "-m", "synthetic PR head")
    return head, os.path.join(workdir, "base")


def make_base(head: str, base: str, diff_text: str) -> str:
    if os.path.exists(base):
        shutil.rmtree(base)
    subprocess.run(["cp", "-a", "--reflink=auto", head, base], check=True)
    _git("-C", base, "apply", "-R", "--whitespace=nowarn", "-", input=diff_text)
    return base


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path) as f:
        return [json.loads(l) for l in f if l.strip()]
