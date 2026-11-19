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
import re
import shutil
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


# ---------------------------------------------------------------- undefined names (pyflakes)
# Files that build their namespace at runtime are skipped: pyflakes can't see those names.
_DYNAMIC_NS = re.compile(r"^\s*from\s+\S+\s+import\s+\*|globals\(\)\s*\[|\bexec\(|__builtins__|builtins\.\w+\s*=", re.M)


def _undefined(src: str, path: str) -> list[tuple[int, str]] | None:
    """(line, name) for every undefined-name use, or None if the file can't be judged."""
    from pyflakes import checker, messages

    if _DYNAMIC_NS.search(src):
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(src, filename=path)
    except (SyntaxError, ValueError, RecursionError):
        return None
    w = checker.Checker(tree, filename=path)
    return [(m.lineno, m.message_args[0]) for m in w.messages
            if isinstance(m, (messages.UndefinedName, messages.UndefinedLocal))]


def undefined_names(files: list[diffmod.FileDiff], head_dir: str, base_dir: str | None) -> list[Candidate]:
    """Names the pull request starts using without defining or importing them (e.g. `reduce`
    on Python 3 without `from functools import reduce`). Reported only on changed lines,
    and only for names that weren't already undefined in the base version."""
    out: list[Candidate] = []
    for fd in files:
        if fd.deleted or fd.is_binary or fd.is_symlink or not fd.path.endswith(".py"):
            continue
        head_src = safe_read(head_dir, fd.path)
        if head_src is None:
            continue
        head = _undefined(head_src, fd.path)
        if not head:
            continue
        before: set[str] = set()
        if fd.old_path:
            if not base_dir:
                continue
            base_src = safe_read(base_dir, fd.old_path)
            base = _undefined(base_src, fd.old_path) if base_src is not None else None
            if base is None:
                continue
            before = {n for _, n in base}
        changed = fd.added_lines
        reported: set[str] = set()
        for line, name in head:
            if name in before or name in reported or line not in changed:
                continue
            reported.add(name)
            src_line = head_src.split("\n")[line - 1].strip() if line <= head_src.count("\n") + 1 else ""
            out.append(Candidate(
                path=fd.path, line=line, end_line=line, severity="high", category="undefined-name",
                title=f"`{name}` is not defined",
                explanation=(f"`{name}` is used here but never defined, imported or assigned in `{fd.path}`, so this "
                             f"line raises `NameError` when it runs" + (f": `{src_line[:120]}`" if src_line else "") + "."),
                failing_scenario=f"Any call that reaches line {line} raises NameError: name '{name}' is not defined.",
                confidence=0.97, tier="confirmed",
                verification={"static": {"check": "undefined-name", "error": f"NameError: name '{name}' is not defined (line {line})",
                                         "line": line}, "outcome": "confirmed"},
            ))
    return out


# ---------------------------------------------------------------- Go and JavaScript parse checks
_GO_ERR = re.compile(r"^(?:\./)?(.+?\.go):(\d+):\d+: (.+)$", re.M)


def _parse_script(lang: str, paths: list[str]) -> str:
    """Print '@@F path' then the parser's complaints for each file. Parsing only: nothing runs."""
    import shlex

    tool = "gofmt -e -l" if lang == "go" else "node --check"
    return "; ".join(f"echo '@@F {p}'; {tool} {shlex.quote(p)} 2>&1 | head -5" for p in paths)


def _parse_errors(output: str, lang: str) -> dict[str, str]:
    errs: dict[str, str] = {}
    cur, loc = None, None
    for line in (output or "").splitlines():
        if line.startswith("@@F "):
            cur, loc = line[4:].strip(), None
            continue
        if not cur:
            continue
        if lang == "go":
            m = _GO_ERR.match(line.strip())
            if m:
                errs.setdefault(cur, f"{m.group(1)}:{m.group(2)}: {m.group(3)}")
        else:
            # node --check prints "<file>:<line>", the source line, a caret, then "SyntaxError: ..."
            m = re.match(r"^(.+?):(\d+)$", line.strip())
            if m and loc is None:
                loc = m.group(2)
            elif "SyntaxError" in line:
                errs.setdefault(cur, f"{cur}:{loc or 1}: {line.strip()}")
    return errs


def _run_parse(lang: str, root: str, paths: list[str], sandbox) -> str | None:
    """Host tool if installed (parsing executes nothing), else the language's sandbox image."""
    import subprocess

    tool = "gofmt" if lang == "go" else "node"
    script = _parse_script(lang, paths)
    if shutil.which(tool):
        try:
            p = subprocess.run(["sh", "-c", script], cwd=root, capture_output=True, text=True, timeout=120,
                               errors="replace")
            return p.stdout + p.stderr
        except subprocess.TimeoutExpired:
            return None
    if sandbox is not None:
        r = sandbox.run(root, lang, script, {}, timeout=120)
        return None if r.error or r.timed_out else r.output
    return None


def _err_line(msg: str, lang: str) -> int:
    m = re.search(r":(\d+):", msg)
    return int(m.group(1)) if m else 1


def parse_regressions_go_js(files: list[diffmod.FileDiff], head_dir: str, base_dir: str | None,
                            sandbox=None) -> list[Candidate]:
    """Changed Go and JavaScript files that the PR leaves unparseable (and whose base parsed).
    New JavaScript files are skipped: bundlers accept syntax plain Node rejects (JSX, ESM in CommonJS)."""
    out: list[Candidate] = []
    for lang, exts in (("go", (".go",)), ("javascript", (".js", ".cjs", ".mjs"))):
        fds = [f for f in files if not (f.deleted or f.is_binary or f.is_symlink) and f.path.endswith(exts)
               and (f.old_path or lang == "go")]
        # Same rule as every host-side read: no symlinks, nothing outside the checkout.
        fds = [f for f in fds if (f.old_path is None or base_dir) and safe_read(head_dir, f.path, 1) is not None]
        if not fds:
            continue
        head_out = _run_parse(lang, head_dir, [f.path for f in fds], sandbox)
        if head_out is None:
            continue
        head_errs = _parse_errors(head_out, lang)
        broken = [f for f in fds if f.path in head_errs]
        if not broken:
            continue
        old = [f.old_path for f in broken if f.old_path and safe_read(base_dir, f.old_path, 1) is not None]
        base_errs: dict[str, str] = {}
        if old:
            base_out = _run_parse(lang, base_dir, old, sandbox)
            if base_out is None:
                continue  # couldn't check the base: stay silent
            base_errs = _parse_errors(base_out, lang)
        for f in broken:
            if f.old_path and (f.old_path in base_errs or f.old_path not in old):
                continue  # didn't parse before either
            msg = head_errs[f.path]
            line = _err_line(msg, lang)
            anchor = _anchor(f, line)
            if anchor is None:
                continue
            name = "Go" if lang == "go" else "Node"
            out.append(Candidate(
                path=f.path, line=anchor, end_line=anchor, severity="critical", category="syntax-error",
                title="This file no longer parses",
                explanation=(f"{name} cannot parse `{f.path}` after this change, so the package or module fails to "
                             f"build or load. The parser reports: `{msg[:200]}`."),
                failing_scenario=f"`{'gofmt -e' if lang == 'go' else 'node --check'} {f.path}` reports a syntax error.",
                confidence=1.0, tier="confirmed",
                verification={"static": {"check": f"{lang}-parse", "error": msg, "line": line,
                                         "base_parses": bool(f.old_path)}, "outcome": "confirmed"},
            ))
    return out
