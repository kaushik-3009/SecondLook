"""Stage 1: an LLM proposes candidate bugs with a concrete failing scenario."""
from __future__ import annotations

import logging

from ..context import ReviewContext
from ..llm import LLM, Ledger
from . import prompts
from .types import Candidate

log = logging.getLogger(__name__)


def propose(llm: LLM, ctx: ReviewContext, ledger: Ledger, *, hunt: bool = False) -> list[Candidate]:
    if not ctx.files:
        return []
    rendered = ctx.render()
    user = rendered + "\n\nList candidate bugs introduced or exposed by this pull request."
    out = llm.json_call(stage="candidates", system=prompts.CANDIDATE_SYSTEM, user=user,
                        schema=prompts.CANDIDATE_SCHEMA, ledger=ledger)
    cands = _parse(out, ctx)
    if hunt:
        cands += hunt_more(llm, ctx, ledger, cands, rendered)
    return cands


def hunt_more(llm: LLM, ctx: ReviewContext, ledger: Ledger, found: list[Candidate], rendered: str) -> list[Candidate]:
    """Second, focused pass for recall: re-read the touched code for the bug classes a first
    pass misses most, excluding what is already listed. Verification still gates everything."""
    known = "\n".join(f"- {c.path}:{c.line} {c.title}" for c in found) or "- (none)"
    user = (rendered + "\n\nAlready reported (do not repeat these or variants of them):\n" + known +
            "\n\nNow hunt specifically for what a first pass misses, in the changed code only: " + prompts.HUNT_FOCUS)
    try:
        out = llm.json_call(stage="hunt", system=prompts.CANDIDATE_SYSTEM, user=user,
                            schema=prompts.CANDIDATE_SCHEMA, ledger=ledger)
    except Exception as e:  # noqa: BLE001 - the hunt is best-effort; stage 1 already succeeded
        log.warning("hunt pass failed: %s", e)
        return []
    seen = {(c.path, c.line) for c in found}
    extra = [c for c in _parse(out, ctx) if all(c.path != p or abs(c.line - l) > 3 for p, l in seen)]
    for c in extra:
        c.verification["source"] = "hunt"
    return extra[:4]


def _parse(out: dict, ctx: ReviewContext) -> list[Candidate]:
    reviewed = {f.path for f in ctx.files}
    cands = []
    for raw in out.get("candidates", [])[:12]:
        try:
            c = Candidate.from_llm(raw)
        except (KeyError, TypeError, ValueError) as e:
            log.warning("malformed candidate %s: %s", raw, e)
            continue
        if c.path not in reviewed:
            # Model sometimes cites a path slightly differently; match by suffix.
            match = [p for p in reviewed if p.endswith(c.path) or c.path.endswith(p)]
            if len(match) != 1:
                c.dropped_reason = "unknown_path"
            else:
                c.path = match[0]
        cands.append(c)
    return cands
