"""New type errors, without a model: run the project's own type checker on both branches.

  TypeScript  `tsc --noEmit` when the project has a tsconfig.json and typescript installed
  Go          `go vet` on the changed packages
  Python      `mypy` on the changed files, only when the project configures mypy and installs it

Checks run in the prepared sandbox, offline, on the pull request and on its base. An
error is reported only if it sits on a line the pull request changed and the base
didn't already have it (compared by file and message, so moved code doesn't count).
"""
from __future__ import annotations

import logging
import re
import shlex
from collections import Counter
from pathlib import Path

from .. import diff as diffmod
from ..context import language_of, safe_read
from .types import Candidate

log = logging.getLogger(__name__)

MAX_REPORTED = 3
_TSC = re.compile(r"^(?P<path>[^\s(][^(]*?)\((?P<line>\d+),\d+\): error (?P<code>TS\d+): (?P<msg>.+)$", re.M)
_VET = re.compile(r"^(?:\./)?(?P<path>[^\s:#][^:]*\.go):(?P<line>\d+):\d+: (?P<msg>.+)$", re.M)
_MYPY = re.compile(r"^(?P<path>[^\s:][^:]*\.pyi?):(?P<line>\d+): error: (?P<msg>.+?)(?:  \[(?P<code>[\w-]+)\])?$", re.M)


def _mypy_configured(repo_dir: str) -> bool:
    if safe_read(repo_dir, "mypy.ini") is not None or safe_read(repo_dir, ".mypy.ini") is not None:
        return True
    for name, marker in (("pyproject.toml", "[tool.mypy]"), ("setup.cfg", "[mypy]")):
        text = safe_read(repo_dir, name)
        if text and marker in text:
            return True
    return False


def plan(files: list[diffmod.FileDiff], head_dir: str) -> list[dict]:
    changed = [f for f in files if not (f.deleted or f.is_binary or f.is_symlink) and f.added_lines]
    langs = {language_of(f.path) for f in changed}
    runs = []
    if langs & {"typescript"} and safe_read(head_dir, "tsconfig.json") is not None:
        runs.append({"language": "typescript", "tool": "tsc", "rx": _TSC,
                     "command": "[ -x node_modules/.bin/tsc ] && node_modules/.bin/tsc --noEmit --pretty false -p . ; true"})
    go_pkgs = sorted({str(Path(f.path).parent) for f in changed if f.path.endswith(".go")})
    if go_pkgs:
        targets = " ".join("./" + p + "/" if p != "." else "." for p in go_pkgs[:5])
        runs.append({"language": "go", "tool": "go vet", "rx": _VET,
                     "command": f"GOFLAGS=-mod=mod go vet {targets} 2>&1; true"})
    py = [f.path for f in changed if f.path.endswith(".py")]
    if py and _mypy_configured(head_dir):
        runs.append({"language": "python", "tool": "mypy", "rx": _MYPY,
                     "command": ("python -c 'import mypy' 2>/dev/null && python -m mypy --no-error-summary --show-error-codes "
                                 "--hide-error-context --no-color-output --no-pretty " + " ".join(shlex.quote(p) for p in py[:20])
                                 + " ; true")})
    return runs


def _errors(run: dict, output: str) -> list[tuple[str, int, str]]:
    out = []
    for m in run["rx"].finditer(output or ""):
        msg = m.group("msg").strip()
        code = m.groupdict().get("code")
        out.append((m.group("path").strip().lstrip("./"), int(m.group("line")), f"{code}: {msg}" if code and run["tool"] == "tsc" else msg))
    return out


def new_errors(verifier, files: list[diffmod.FileDiff], head_dir: str, base_dir: str | None) -> list[Candidate]:
    if not (verifier.sandbox and base_dir):
        return []
    by_path = {f.path: f for f in files}
    out: list[Candidate] = []
    for run in plan(files, head_dir):
        lang = run["language"]
        if not verifier.prepare(head_dir, base_dir, lang):
            continue
        t = {"test_path": ".sltypecheck", "test_code": "", "command": run["command"]}
        head = verifier._run(head_dir, lang, t)
        if head.error or head.timed_out:
            continue
        head_errs = _errors(run, head.output)
        if not head_errs:
            continue
        base = verifier._run(base_dir, lang, t)
        if base.error or base.timed_out:
            continue
        # Compare by (file, message), counted: an error the base already had, wherever it was, is not new.
        before = Counter((p, m) for p, _, m in _errors(run, base.output))
        for path, line, msg in head_errs:
            if before[(path, msg)] > 0:
                before[(path, msg)] -= 1
                continue
            fd = by_path.get(path)
            if fd is None or line not in fd.added_lines or len(out) >= MAX_REPORTED:
                continue
            if any(c.path == path and c.line == line for c in out):
                continue
            out.append(Candidate(
                path=path, line=line, end_line=line, severity="high", category="type-error",
                title=f"New {run['tool']} error: {msg[:120]}",
                explanation=(f"`{run['tool']}` reports this on the pull request and not on the base branch: {msg}. "
                             "It's the project's own type checker, run with the project's configuration."),
                failing_scenario=f"`{run['tool']}` fails on line {line} of `{path}` after this change.",
                confidence=0.95, tier="confirmed",
                verification={"static": {"check": run["tool"], "error": f"{path}:{line}: {msg}", "line": line},
                              "outcome": "confirmed"},
            ))
    return out
