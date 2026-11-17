"""Pipeline orchestration, independent of GitHub (the benchmark calls this too)."""
from __future__ import annotations

import logging
import time
from collections import Counter

from .. import context as ctxmod
from ..llm import LLM, Ledger
from ..repo_config import RepoConfig
from ..sandbox import Sandbox
from . import candidates as stage1
from . import filter as stage3
from .types import Candidate, ReviewInputs, ReviewOptions, ReviewResult
from .verify import Verifier

log = logging.getLogger(__name__)


class Cancelled(Exception):
    """Raised at a checkpoint when the review was superseded by a newer push."""


def run_review(
    inp: ReviewInputs,
    cfg: RepoConfig,
    llm: LLM,
    sandbox: Sandbox | None,
    opts: ReviewOptions = ReviewOptions(),
    *,
    judge_llm: LLM | None = None,
    check_cancelled=lambda: None,
    ledger: Ledger | None = None,
) -> ReviewResult:
    ledger = ledger or Ledger()
    timings: dict[str, float] = {}
    t0 = time.monotonic()

    ctx = ctxmod.build(inp.head_dir, inp.repo, inp.title, inp.body, inp.diff, cfg, repo_context=opts.repo_context)
    rendered_len = len(ctx.render())
    timings["context"] = time.monotonic() - t0
    check_cancelled()

    t = time.monotonic()
    cands = stage1.propose(llm, ctx, ledger, hunt=opts.hunt or cfg.deep_review)
    timings["candidates"] = time.monotonic() - t
    check_cancelled()

    verifier = Verifier(llm, sandbox, ledger, judge_llm=judge_llm, check_cancelled=check_cancelled,
                        sandbox_cfg=cfg.sandbox, setup_env={"SL_GO_MODULE": f"github.com/{inp.repo}"},
                        unproven_min_confidence=cfg.unproven_min_confidence)
    t = time.monotonic()
    if opts.verify:
        live = [c for c in cands if c.dropped_reason is None and not cfg.ignored(c.path)]
        live.sort(key=lambda c: -c.confidence)
        to_verify = live[: opts.max_candidates_to_verify]
        for c in live[opts.max_candidates_to_verify:]:
            c.dropped_reason = "not_verified_budget"
            c.tier = "unverified"
        verifier.verify_all(to_verify, ctx, inp.head_dir, inp.base_dir if cfg.sandbox.enabled else None,
                            parallelism=opts.parallelism, skeptic=opts.skeptic_for_untestable)
    timings["verify"] = time.monotonic() - t

    t = time.monotonic()
    posted = stage3.select(cands, ctx.files, cfg, inp.head_dir, verification_enabled=opts.verify)
    timings["filter"] = time.monotonic() - t
    timings["total"] = time.monotonic() - t0

    by_stage = Counter()
    for u in ledger.calls:
        by_stage[u.stage] += u.cost
    return ReviewResult(
        candidates=cands,
        posted=posted,
        usage={"input_tokens": ledger.input_tokens, "output_tokens": ledger.output_tokens,
               "cost_usd": round(ledger.cost, 6), "llm_calls": len(ledger.calls),
               "cost_by_stage": {k: round(v, 6) for k, v in by_stage.items()},
               "cached_calls": sum(1 for u in ledger.calls if u.cached)},
        timings={k: round(v, 3) for k, v in timings.items()},
        context_chars=rendered_len,
        skipped_files=ctx.skipped_files,
        sandbox_seconds=round(verifier.sandbox_seconds, 2),
    )
