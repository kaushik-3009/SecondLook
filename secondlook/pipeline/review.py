"""Pipeline orchestration, independent of GitHub (the benchmark calls this too)."""
from __future__ import annotations

import logging
import time
from collections import Counter

from .. import context as ctxmod
from .. import diff as diffmod
from .. import suggest_config
from ..llm import LLM, Ledger
from ..repo_config import RepoConfig
from ..sandbox import Sandbox
from . import candidates as stage1
from . import filter as stage3
from . import existing_tests, static_checks, type_checks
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

    ctx = ctxmod.build(inp.head_dir, inp.repo, inp.title, inp.body, inp.diff, cfg, repo_context=opts.repo_context,
                       base_dir=inp.base_dir if opts.repo_context else None)
    rendered_len = len(ctx.render())
    timings["context"] = time.monotonic() - t0
    check_cancelled()

    # Model-free checks first: their result decides whether running tests can work at all.
    static, all_files = [], []
    if opts.static_checks and cfg.static_checks:
        all_files = diffmod.parse(inp.diff)  # every changed file, including ones too large to show the model
        static = static_checks.syntax_regressions(all_files, inp.head_dir, inp.base_dir)
        parse_failed = {c.path for c in static}
        try:
            static += [c for c in static_checks.undefined_names(all_files, inp.head_dir, inp.base_dir)
                       if c.path not in parse_failed]
            static += static_checks.parse_regressions_go_js(
                all_files, inp.head_dir, inp.base_dir, sandbox if cfg.sandbox.enabled else None)
        except Exception:  # noqa: BLE001 - optional evidence must never fail a review
            log.exception("static checks failed")
    unparseable = {c.path for c in static if c.category == "syntax-error"}

    t = time.monotonic()
    cands = stage1.propose(llm, ctx, ledger, hunt=opts.hunt or cfg.deep_review)
    timings["candidates"] = time.monotonic() - t
    check_cancelled()

    verifier = Verifier(llm, sandbox, ledger, judge_llm=judge_llm, check_cancelled=check_cancelled,
                        sandbox_cfg=cfg.sandbox, setup_env={"SL_GO_MODULE": f"github.com/{inp.repo}"},
                        unproven_min_confidence=cfg.unproven_min_confidence,
                        double_check_refutations=cfg.double_check_refutations, explore=cfg.explore)
    t = time.monotonic()
    if opts.verify and cfg.existing_tests and sandbox is not None and cfg.sandbox.enabled and not unparseable:
        # The project's own tests, on both branches: confirmed findings without a model.
        try:
            regs = existing_tests.regressions(verifier, all_files or diffmod.parse(inp.diff), inp.head_dir, inp.base_dir)
        except Exception:  # noqa: BLE001 - optional evidence must never fail a review
            log.exception("existing tests check failed")
            regs = []
        static = static + regs
    if opts.verify and cfg.type_checks and sandbox is not None and cfg.sandbox.enabled and not unparseable:
        try:
            static = static + type_checks.new_errors(verifier, all_files or diffmod.parse(inp.diff), inp.head_dir, inp.base_dir)
        except Exception:  # noqa: BLE001 - optional evidence must never fail a review
            log.exception("type checks failed")
    timings["existing_tests"] = time.monotonic() - t

    t = time.monotonic()
    if opts.verify:
        live = [c for c in cands if c.dropped_reason is None and not cfg.ignored(c.path)]
        if any(p.endswith(static_checks.PY_EXT) for p in unparseable):
            # A Python test would only hit the import error the static check already reports;
            # skip writing tests that cannot run (and their model calls).
            for c in live:
                if c.path.endswith(static_checks.PY_EXT):
                    c.verification.update(outcome="not_executed",
                                          not_executed_reason=f"{', '.join(sorted(unparseable))} does not parse")
                    c.tier = "plausible" if c.confidence >= cfg.unproven_min_confidence else "unverified"
            live = [c for c in live if not c.path.endswith(static_checks.PY_EXT)]
        live.sort(key=lambda c: -c.confidence)
        to_verify = live[: opts.max_candidates_to_verify]
        for c in live[opts.max_candidates_to_verify:]:
            c.dropped_reason = "not_verified_budget"
            c.tier = "unverified"
        verifier.verify_all(to_verify, ctx, inp.head_dir, inp.base_dir if cfg.sandbox.enabled else None,
                            parallelism=opts.parallelism, skeptic=opts.skeptic_for_untestable)
    timings["verify"] = time.monotonic() - t

    files = ctx.files
    if static:
        cands = static + cands
        known = {f.path for f in files}
        extra = all_files or diffmod.parse(inp.diff)
        files = files + [f for f in extra if f.path not in known and any(c.path == f.path for c in static)]

    t = time.monotonic()
    posted = stage3.select(cands, files, cfg, inp.head_dir, verification_enabled=opts.verify)
    timings["filter"] = time.monotonic() - t
    timings["total"] = time.monotonic() - t0

    notes: list[str] = []
    stuck = [c for c in cands if c.verification.get("outcome") in ("inconclusive", "untestable")]
    if stuck and sandbox is not None and cfg.sandbox.enabled:
        try:
            hint = suggest_config.hint_for_review(inp.head_dir, cfg)
        except Exception:  # noqa: BLE001 - a hint must never fail a review
            log.exception("suggest-config hint failed")
            hint = None
        if hint:
            notes.append(hint)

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
        notes=notes,
    )
