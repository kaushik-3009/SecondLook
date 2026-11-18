"""Deterministic checks that need no model: a changed file that no longer parses.

A pull request that leaves a Python file unparseable (a bad merge, or a paste with
`# ... rest unchanged` where function bodies used to be) breaks every import of it.
The sandbox sees that only as an import error, which it must treat as
"inconclusive" for a model-written test, so the review would stay silent about the
most certain bug there is. This check reports it directly, with the parser's error
as proof.

A file is reported only when the PR *introduces* the failure: the base version
parsed (or the file is new). Code that never parsed with this interpreter
(Python 2, templated sources) is left alone.
"""
from __future__ import annotations

import ast
import warnings

from .. import diff as diffmod
from ..context import safe_read
from .types import Candidate

PY_EXT = (".py", ".pyi")


def _py_error(src: str) -> SyntaxError | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # e.g. invalid escape sequences are warnings, not errors
            ast.parse(src)
    except SyntaxError as e:  # IndentationError and TabError are subclasses
        return e
    except (ValueError, RecursionError):  # null bytes, absurd nesting: not something to comment on
        return None
    return None


def _anchor(fd: diffmod.FileDiff, line: int) -> int | None:
    """Comment on the error line if the diff shows it, else on the closest line the PR added."""
    near = diffmod.nearest_commentable(fd, line)
    if near is not None:
        return near
    added = fd.added_lines or fd.commentable_lines
    return min(added, key=lambda l: abs(l - line), default=None)


def syntax_regressions(files: list[diffmod.FileDiff], head_dir: str, base_dir: str | None) -> list[Candidate]:
    out: list[Candidate] = []
    for fd in files:
        if fd.deleted or fd.is_binary or fd.is_symlink or not fd.path.endswith(PY_EXT):
            continue
        head_src = safe_read(head_dir, fd.path)
        if head_src is None:
            continue
        err = _py_error(head_src)
        if err is None:
            continue
        if fd.old_path and base_dir:
            base_src = safe_read(base_dir, fd.old_path)
            if base_src is None or _py_error(base_src) is not None:
                continue  # did not parse before either (or unreadable): not this PR's doing
        elif fd.old_path and not base_dir:
            continue  # cannot tell whether the PR introduced it
        line = max(1, err.lineno or 1)
        anchor = _anchor(fd, line)
        if anchor is None:
            continue
        src_lines = head_src.split("\n")
        shown = src_lines[line - 1].rstrip() if line <= len(src_lines) else ""
        kind = type(err).__name__
        message = f"{kind}: {err.msg} (line {line})"
        out.append(Candidate(
            path=fd.path, line=anchor, end_line=anchor, severity="critical", category="syntax-error",
            title=f"This file no longer parses: {err.msg}",
            explanation=(f"Python cannot parse `{fd.path}` after this change, so any import of it fails and the "
                         f"code in it cannot run. The parser stops at line {line}"
                         + (f": `{shown.strip()[:120]}`" if shown.strip() else "") + ". "
                         "Look for a body that was replaced by a placeholder comment, a lost indentation "
                         "level, or a merge leftover nearby."),
            failing_scenario=f"`python -c \"import ast; ast.parse(open('{fd.path}').read())\"` raises {message}.",
            confidence=1.0,
            tier="confirmed",
            verification={"static": {"check": "python-parse", "error": message, "line": line,
                                     "base_parses": bool(fd.old_path)}, "outcome": "confirmed"},
        ))
    return out
