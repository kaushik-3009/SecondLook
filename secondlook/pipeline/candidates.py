"""Stage 1: an LLM proposes candidate bugs with a concrete failing scenario."""
from __future__ import annotations

import logging

from ..context import ReviewContext
from ..llm import LLM, Ledger
from . import prompts
from .types import Candidate

log = logging.getLogger(__name__)


def propose(llm: LLM, ctx: ReviewContext, ledger: Ledger) -> list[Candidate]:
    if not ctx.files:
        return []
    user = ctx.render() + "\n\nList candidate bugs introduced or exposed by this pull request."
    out = llm.json_call(stage="candidates", system=prompts.CANDIDATE_SYSTEM, user=user,
                        schema=prompts.CANDIDATE_SCHEMA, ledger=ledger)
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
