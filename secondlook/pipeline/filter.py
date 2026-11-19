"""Stage 3: drop noise, dedupe, rank, cap.

Order of gates (each records a `dropped_reason`, which feeds the dashboard and
the ablation analysis):
  unknown_path -> ignored_path -> style -> refuted -> outside_diff -> below_tier
  -> below_severity -> duplicate -> over_limit
"""
from __future__ import annotations

import re
from pathlib import Path

from .. import diff as diffmod
from ..context import safe_read
from ..repo_config import RepoConfig
from .types import Candidate

STYLE_RX = re.compile(
    r"\b(naming|renam(e|ing)|style|formatting|whitespace|indentation|typo|docstring|comment(s)? (is|are)|readab|"
    r"consider (using|adding|refactor)|nit\b|unused import|line too long|missing (type )?annotation|"
    r"missing tests?|add (a )?test|prefer )", re.I)


def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]{3,}", s.lower()))


def _similar(a: Candidate, b: Candidate) -> bool:
    if a.path != b.path:
        return False
    if abs(a.line - b.line) <= 3:
        return True
    ta, tb = _tokens(a.title), _tokens(b.title)
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) > 0.6


def select(
    cands: list[Candidate],
    files: list[diffmod.FileDiff],
    cfg: RepoConfig,
    head_dir: str | None,
    *,
    verification_enabled: bool = True,
) -> list[Candidate]:
    by_path = {f.path: f for f in files}
    alive: list[Candidate] = []
    for c in cands:
        if c.dropped_reason == "unknown_path":
            continue
        if not verification_enabled and c.tier == "unverified":
            # Ablation baseline: no execution, tier comes from the model's own confidence.
            c.tier = "plausible" if c.confidence >= 0.6 else "unverified"
        c.compute_score()
        if cfg.ignored(c.path):
            c.dropped_reason = "ignored_path"
        elif c.category != "custom-rule" and (STYLE_RX.search(c.title) and c.category in ("other",)
                                               or STYLE_RX.search(c.title + " " + c.explanation[:80]) and c.severity == "low"):
            c.dropped_reason = "style"
        elif c.category in cfg.ignore_categories:
            c.dropped_reason = "ignored_category"
        elif c.tier != "confirmed" and c.category in cfg.quiet_categories:
            c.dropped_reason = "team_dismissed"  # learned from this repo's feedback; proof still posts
        elif c.tier == "refuted":
            c.dropped_reason = c.dropped_reason or "refuted"
        elif c.path not in by_path:
            c.dropped_reason = "outside_diff"
        else:
            fd = by_path[c.path]
            line = diffmod.nearest_commentable(fd, c.line)
            if line is None:
                c.dropped_reason = "outside_diff"
            elif not cfg.passes_tier(c.tier):
                c.dropped_reason = "below_tier"
            elif not cfg.passes_severity(c.severity):
                c.dropped_reason = "below_severity"
            else:
                c.comment_line = line
                _anchor_fix(c, fd, cfg)
                text = ""
                src = (safe_read(head_dir, c.path) or "").split("\n") if head_dir else []
                text = _window(src, line)
                c.compute_fingerprint(text or c.title)
        if c.dropped_reason is None:
            alive.append(c)

    alive.sort(key=lambda c: (-c.score, c.path, c.line))
    kept: list[Candidate] = []
    for c in alive:
        if any(_similar(c, k) or c.fingerprint == k.fingerprint for k in kept):
            c.dropped_reason = "duplicate"
            continue
        if len(kept) >= cfg.max_comments:
            c.dropped_reason = "over_limit"
            continue
        kept.append(c)
    return kept


def _window(src: list[str], line: int) -> str:
    """Flagged line plus its nearest non-blank neighbours: identical-looking lines
    (`return nil, err`) in different places get different fingerprints, while the
    fingerprint still survives line-number shifts."""
    if not (0 < line <= len(src)):
        return ""
    before = next((src[i] for i in range(line - 2, -1, -1) if src[i].strip()), "")
    after = next((src[i] for i in range(line, len(src)) if src[i].strip()), "")
    return "\n".join((before, src[line - 1], after))


def _anchor_fix(c: Candidate, fd: diffmod.FileDiff, cfg: RepoConfig) -> None:
    """A suggestion block replaces exactly the commented line range, so it is
    only usable if every line of the fix range is commentable in the diff and the
    range covers the flagged line."""
    if not (cfg.suggestions and c.fix):
        c.fix = c.fix if cfg.suggestions else None
        return
    rng = set(range(c.fix.start_line, c.fix.end_line + 1))
    if rng <= fd.commentable_lines and c.fix.start_line <= c.comment_line <= c.fix.end_line and len(rng) <= 30:
        c.comment_start_line = c.fix.start_line if c.fix.start_line != c.fix.end_line else None
        c.comment_line = c.fix.end_line
    else:
        c.verification["fix_not_anchorable"] = True
