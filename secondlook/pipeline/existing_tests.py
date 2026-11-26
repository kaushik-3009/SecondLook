"""Run the project's own tests near the change, on the pull request and on its base.

A test that already exists, passes on the base branch and fails on the pull
request is the strongest evidence there is, and it costs no model call. This runs
before any generated test: for each changed Python file, the closest existing
test files; for each changed Go package, that package's tests. Only tests that
fail on the head and pass on the base are reported, so tests that were already
broken, flaky in both runs, or need missing services stay silent.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shlex
from pathlib import Path

from .. import diff as diffmod
from ..context import is_test_path, language_of, related_tests
from .types import Candidate

log = logging.getLogger(__name__)

SUPPORTED = ("python", "go", "javascript", "typescript")
JS = ("javascript", "typescript")
MAX_PY_FILES = 4
MAX_JS_FILES = 4
MAX_GO_PACKAGES = 3
MAX_REPORTED = 3

_PY_FAILED = re.compile(r"^FAILED (\S+?)(?: - |$)", re.M)
_GO_FAILED = re.compile(r"^\s*--- FAIL: (\S+)", re.M)


def _changed_sources(files: list[diffmod.FileDiff]) -> list[diffmod.FileDiff]:
    return [f for f in files if not (f.deleted or f.is_binary or f.is_symlink) and language_of(f.path) in SUPPORTED
            and not is_test_path(f.path) and (f.added_lines or f.commentable_lines)]


def _first_changed_line(fd: diffmod.FileDiff) -> int | None:
    lines = sorted(fd.added_lines or fd.commentable_lines)
    return lines[0] if lines else None


def js_runner(repo_dir: str) -> str | None:
    """jest, vitest or mocha, from the root package.json (dependencies or the test script)."""
    from ..context import safe_read

    text = safe_read(repo_dir, "package.json")
    if not text:
        return None
    try:
        pkg = json.loads(text)
    except ValueError:
        return None
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    script = ((pkg.get("scripts") or {}).get("test") or "")
    for runner in ("vitest", "jest", "mocha"):
        if runner in deps or re.search(rf"\b{runner}\b", script):
            return runner
    return None


def _js_command(runner: str, test_file: str) -> str:
    f = shlex.quote(test_file)
    return {"jest": f"npx --no-install jest --ci --runTestsByPath {f}",
            "vitest": f"npx --no-install vitest run {f}",
            "mocha": f"npx --no-install mocha {f}"}[runner]


def plan(files: list[diffmod.FileDiff], head_dir: str, base_dir: str) -> list[dict]:
    """Which test runs to do: [{language, command(ids), target file, ...}]."""
    runs: list[dict] = []
    sources = _changed_sources(files)
    py_tests: dict[str, diffmod.FileDiff] = {}
    for fd in (f for f in sources if language_of(f.path) == "python"):
        for t in related_tests(head_dir, fd.path, []):
            # Only tests the base also has: a brand-new test can't "pass on the base".
            if language_of(t) == "python" and t not in py_tests and os.path.isfile(os.path.join(base_dir, t)):
                py_tests[t] = fd
    for t, fd in list(py_tests.items())[:MAX_PY_FILES]:
        runs.append({"language": "python", "target": fd, "test_file": t,
                     "command": f"python -m pytest -q -rf -p no:cacheprovider {shlex.quote(t)}"})
    runner = js_runner(head_dir) if any(language_of(f.path) in JS for f in sources) else None
    if runner and runner == js_runner(base_dir):
        js_tests: dict[str, diffmod.FileDiff] = {}
        for fd in (f for f in sources if language_of(f.path) in JS):
            for t in related_tests(head_dir, fd.path, []):
                if language_of(t) in JS and t not in js_tests and os.path.isfile(os.path.join(base_dir, t)):
                    js_tests[t] = fd
        for t, fd in list(js_tests.items())[:MAX_JS_FILES]:
            # Pass/fail per test file: runners report failing test names in too many formats to parse.
            runs.append({"language": language_of(fd.path), "target": fd, "test_file": t, "runner": runner,
                         "command": _js_command(runner, t)})
    seen_pkgs: set[str] = set()
    for fd in (f for f in sources if language_of(f.path) == "go"):
        pkg = str(Path(fd.path).parent) or "."
        if pkg in seen_pkgs or len(seen_pkgs) >= MAX_GO_PACKAGES:
            continue
        has_tests = any(p.name.endswith("_test.go") for p in Path(base_dir, pkg).glob("*_test.go"))
        if not has_tests:
            continue
        seen_pkgs.add(pkg)
        runs.append({"language": "go", "target": fd, "package": pkg,
                     "command": f"go test -count=1 ./{pkg}/" if pkg != "." else "go test -count=1 ."})
    return runs


def _failed(language: str, output: str) -> list[str]:
    rx = _PY_FAILED if language == "python" else _GO_FAILED
    out = []
    for m in rx.finditer(output or ""):
        name = m.group(1)
        if language == "go":
            name = name.split("/")[0]  # subtests fail their parent
        if name not in out:
            out.append(name)
    return out


def _base_command(run: dict, names: list[str]) -> str:
    if run["language"] in JS:
        return run["command"]
    if run["language"] == "python":
        return "python -m pytest -q -rf -p no:cacheprovider " + " ".join(shlex.quote(n) for n in names)
    pkg = run["package"]
    pattern = "^(" + "|".join(re.escape(n) for n in names) + ")$"
    return f"go test -count=1 -run {shlex.quote(pattern)} " + (f"./{pkg}/" if pkg != "." else ".")


def regressions(verifier, files: list[diffmod.FileDiff], head_dir: str, base_dir: str | None) -> list[Candidate]:
    """Confirmed findings for existing tests that this change breaks. `verifier` provides the
    prepared sandbox (same environment the generated tests use)."""
    if not (verifier.sandbox and base_dir):
        return []
    from .verify import classify

    out: list[Candidate] = []
    for run in plan(files, head_dir, base_dir):
        if len(out) >= MAX_REPORTED:
            break
        lang = run["language"]
        if not verifier.prepare(head_dir, base_dir, lang):
            continue
        t = {"test_path": ".slexisting", "test_code": "", "command": run["command"]}
        head = verifier._run(head_dir, lang, t)
        if head.error or head.timed_out or head.exit_code == 0:
            continue
        if lang in JS:
            # Whole test file; a module-resolution or syntax error is infrastructure, not a result.
            failed = [run["test_file"]] if classify(lang, head) == "fail" else []
        else:
            failed = _failed(lang, head.output)
        if not failed:
            continue  # collection/build error or similar: not a test result
        base = verifier._run(base_dir, lang, {**t, "command": _base_command(run, failed)})
        if base.error or base.timed_out or classify(lang, base) != "pass":
            continue  # also fails (or can't run) before the change: not this PR's doing
        still = failed if lang in JS else [n for n in failed if n not in _failed(lang, base.output)]
        if not still:
            continue
        fd = run["target"]
        line = _first_changed_line(fd)
        if line is None:
            continue
        names = ", ".join(f"`{n}`" for n in still[:3]) + (" and others" if len(still) > 3 else "")
        tail = "\n".join(head.output.strip().splitlines()[-30:])
        out.append(Candidate(
            path=fd.path, line=line, end_line=line, severity="high", category="regression",
            title=f"Existing test{'s' if len(still) > 1 else ''} {names} fail{'' if len(still) > 1 else 's'} after this change",
            explanation=(f"{names} pass{'' if len(still) > 1 else 'es'} on the base branch and fail{'' if len(still) > 1 else 's'} "
                         f"with this pull request, so the change to `{fd.path}` breaks behaviour the project already tests."),
            failing_scenario=f"`{run['command']}` fails on this pull request; the same tests pass on the base branch.",
            confidence=1.0, tier="confirmed",
            verification={"outcome": "confirmed", "existing_tests": {
                "command": run["command"], "failed": still, "output": tail[-3000:],
                "base_command": _base_command(run, still)}},
        ))
    return out
