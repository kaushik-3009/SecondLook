"""Stage 2: try to confirm each candidate by executing a targeted test.

For each candidate:
  1. The LLM writes a test asserting correct behaviour (should FAIL if the bug is real).
  2. Run it offline in the sandbox against HEAD. Infrastructure failures (import /
     compile / collection errors) get up to `max_repairs` repair rounds.
  3. If it fails on HEAD, run the same test against BASE (differential testing):
     a test that also fails before the PR is evidence of a broken expectation or a
     pre-existing bug, not a bug this PR introduced.
  4. A judge LLM reads claim + test + both outputs and rules confirmed /
     not_demonstrated / test_invalid. Being strict here is where precision comes from.

Tiers: confirmed (proven by execution) > plausible (couldn't execute, but a skeptic
pass upheld it) > unverified > refuted (test passed on HEAD, or judged invalid twice).
"""
from __future__ import annotations

import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import coverage
from ..context import ReviewContext, language_of, safe_read
from ..llm import LLM, Ledger, LLMError
from ..sandbox import RunResult, Sandbox
from . import prompts
from .types import Candidate

log = logging.getLogger(__name__)

INFRA_PATTERNS = {
    "python": [r"ModuleNotFoundError", r"ImportError while importing", r"ERROR collecting", r"SyntaxError",
               r"IndentationError", r"no tests ran", r"fixture '.*' not found", r"file or directory not found",
               r"usage: .*pytest", r"command not found"],
    "go": [r"\[build failed\]", r"\[setup failed\]", r"no test files", r"cannot find package", r"undefined: ",
           r"syntax error", r"imported and not used", r"declared and not used", r"no required module",
           r"testing: warning: no tests to run", r"command not found", r"module lookup disabled",
           r"cannot find module providing package", r"missing go\.sum entry", r"go: updates to go\.mod needed",
           r"requires go >= ", r"toolchain not available", r"go: downloading .*\n.*dial tcp"],
    "javascript": [r"SyntaxError", r"Cannot find module", r"ERR_MODULE_NOT_FOUND", r"ERR_REQUIRE_ESM",
                   r"No tests found", r"is not defined\b.*\n.*at .*secondlook", r"command not found",
                   r"Cannot use import statement outside a module", r"TS\d{4}:", r"MODULE_NOT_FOUND",
                   r"code: 'ERR_[A-Z_]+'", r"ERR_UNKNOWN_FILE_EXTENSION", r"esm-utils\.js", r"uncaught exceptions?\b",
                   r"Error \[ERR_", r"npm (ERR!|error) code", r"EAI_AGAIN", r"getaddrinfo", r"ENOTFOUND"],
}
INFRA_PATTERNS["typescript"] = INFRA_PATTERNS["javascript"]
INFRA_PATTERNS["java"] = [r"COMPILATION ERROR", r"cannot find symbol", r"No tests were executed",
                          r"No tests found for given includes", r"Could not resolve dependencies",
                          r"offline mode", r"Could not resolve all", r"Failed to execute goal", r"FAILURE: Build failed",
                          r"command not found", r"Unsupported class file major version", r"error: package .* does not exist"]


def classify(language: str, res: RunResult) -> str:
    """pass | fail | infra"""
    if res.error or res.timed_out:
        return "infra"
    if res.exit_code == 0:
        # `go test -run` with a mismatched name passes vacuously.
        if language == "go" and "no tests to run" in res.output:
            return "infra"
        if language == "python" and re.search(r"\b0 passed|no tests ran", res.output):
            return "infra"
        return "pass"
    if language == "python" and res.exit_code in (2, 3, 4, 5):
        return "infra"
    if not res.output.strip():
        return "infra"  # a silent non-zero exit demonstrates nothing
    if language == "java" and re.search(r"There (are|were) test failures|Tests run: \d+, Failures: [1-9]|"
                                        r"Tests run: \d+, Failures: \d+, Errors: [1-9]|tests completed, \d+ failed", res.output):
        return "fail"  # Maven/Gradle report failing tests before their generic BUILD FAILURE
    for pat in INFRA_PATTERNS.get(language, []):
        if re.search(pat, res.output):
            return "infra"
    return "fail"


def _numbered_file(repo_dir: str, path: str, center: int, radius: int = 400) -> str:
    text = safe_read(repo_dir, path)
    if text is None:
        return "(file not available)"
    lines = text.split("\n")
    lo, hi = max(0, center - radius), min(len(lines), center + radius)
    return "\n".join(f"{i+1:>5}  {lines[i]}" for i in range(lo, hi))


def _claim(c: Candidate) -> str:
    return (f"Suspected bug in `{c.path}` line {c.line}-{c.end_line} ({c.severity}, {c.category}): {c.title}\n"
            f"Explanation: {c.explanation}\nFailing scenario: {c.failing_scenario}")


class Verifier:
    def __init__(self, llm: LLM, sandbox: Sandbox | None, ledger: Ledger, *, max_repairs: int = 2,
                 judge_llm: LLM | None = None, check_cancelled=lambda: None, sandbox_cfg=None,
                 setup_env: dict | None = None, unproven_min_confidence: float = 0.85,
                 double_check_refutations: bool = False, explore: bool = False):
        self.setup_env = setup_env or {}
        # A second, differently-angled test must also pass before a suspicion is dropped.
        self.double_check_refutations = double_check_refutations
        # Let the model run a short probe script before it writes the test.
        self.explore = explore
        self.unproven_min_confidence = unproven_min_confidence
        self.llm, self.sandbox, self.ledger = llm, sandbox, ledger
        self.judge = judge_llm or llm
        self.max_repairs = max_repairs
        self.check_cancelled = check_cancelled
        self.sandbox_cfg = sandbox_cfg
        self.sandbox_seconds = 0.0
        self._prepared: dict[str, RunResult] = {}
        self._prep_lock = threading.Lock()
        from ..config import get_settings

        self.env_cache = os.environ.get("SECONDLOOK_ENV_CACHE") or os.path.join(get_settings().workdir, "envcache")

    # ------------------------------------------------------------------
    def prepare(self, head_dir: str, base_dir: str | None, language: str) -> bool:
        if not self.sandbox:
            return False
        with self._prep_lock:  # candidates verify in parallel; install once
            return self._prepare_locked(head_dir, base_dir, language)

    def _prepare_locked(self, head_dir: str, base_dir: str | None, language: str) -> bool:
        cfg = self.sandbox_cfg
        ok = True
        for d in filter(None, [head_dir, base_dir]):
            if d in self._prepared:
                continue
            r = self.sandbox.prepare(d, language, image=getattr(cfg, "image", None), setup=getattr(cfg, "setup", None),
                                     env_cache=self.env_cache, env=self.setup_env)
            self.sandbox_seconds += r.duration
            self._prepared[d] = r
            ok = ok and r.exit_code == 0
        return ok

    def verify_all(self, cands: list[Candidate], ctx: ReviewContext, head_dir: str, base_dir: str | None,
                   *, parallelism: int = 3, skeptic: bool = True) -> None:
        def one(c: Candidate) -> None:
            try:
                self.check_cancelled()
                self.verify(c, ctx, head_dir, base_dir, skeptic=skeptic)
            except LLMError as e:
                c.verification.setdefault("errors", []).append(str(e))
            except Exception as e:  # noqa: BLE001 - one bad candidate must not sink the review
                if type(e).__name__ == "Cancelled":
                    raise
                log.exception("verification crashed")
                c.verification.setdefault("errors", []).append(f"{type(e).__name__}: {e}")

        with ThreadPoolExecutor(max_workers=max(1, parallelism)) as ex:
            list(ex.map(one, cands))

    # ------------------------------------------------------------------
    def verify(self, c: Candidate, ctx: ReviewContext, head_dir: str, base_dir: str | None, *, skeptic: bool = True) -> None:
        language = language_of(c.path) or "unknown"
        v = c.verification
        v["language"] = language
        can_execute = bool(self.sandbox) and language in ("python", "go", "javascript", "typescript", "java")
        if can_execute:
            self.prepare(head_dir, base_dir, language)
            outcome = self._execute(c, ctx, head_dir, base_dir, language)
            v["outcome"] = outcome
            if outcome in ("confirmed", "refuted"):
                c.tier = outcome
                if outcome == "confirmed":
                    self._check_fix(c, head_dir, language)
                return
            if outcome == "preexisting":
                c.tier = "plausible" if c.confidence >= self.unproven_min_confidence else "unverified"
                return
        else:
            v["outcome"] = "not_executed"
        # Could not settle it by execution. Default policy (measured, see docs/EVALUATION.md): the
        # model's own confidence decides. A skeptic pass is optional; on the benchmark it vetoed too
        # many real bugs.
        if not skeptic:
            c.tier = "plausible" if c.confidence >= self.unproven_min_confidence else "unverified"
            return
        if skeptic:
            s = self.judge.json_call(
                stage="skeptic", system=prompts.SKEPTIC_SYSTEM,
                user=f"{_claim(c)}\n\nCode of `{c.path}`:\n{_numbered_file(head_dir, c.path, c.line, 250)}\n\n"
                     f"PR context:\n{ctx.render()[:60000]}",
                schema=prompts.SKEPTIC_SCHEMA, ledger=self.ledger, max_tokens=16000)
            v["skeptic"] = s
            if s.get("upheld") and float(s.get("confidence", 0)) >= 0.7:
                c.tier = "plausible"
            elif not s.get("upheld"):
                c.tier = "refuted" if v.get("outcome") == "not_executed" else "unverified"
                c.dropped_reason = c.dropped_reason or "skeptic_refuted"

    def _write_test(self, c: Candidate, ctx: ReviewContext, head_dir: str, history: list[str], *, probe: str = "") -> dict:
        user = [
            _claim(c),
            f"\nSource of `{c.path}` at the PR head (line-numbered):\n```\n{_numbered_file(head_dir, c.path, c.line)}\n```",
        ]
        if probe:
            user.append("\n" + probe)
        if history:
            user.append("\n" + prompts.REPAIR_PREAMBLE + "\n" + "\n---\n".join(history[-2:]))
        return self.llm.json_call(stage="write_test", system=prompts.WRITE_TEST_SYSTEM, user="\n".join(user),
                                  user_prefix=self._shared_prefix(ctx), schema=prompts.WRITE_TEST_SCHEMA,
                                  ledger=self.ledger, max_tokens=24000)

    def _shared_prefix(self, ctx: ReviewContext) -> str:
        """Identical for every candidate of a PR, so it is prompt-cached."""
        parts = ["PR diff:\n" + "\n".join(f.annotated() for f in ctx.files)[:30000]]
        if ctx.test_framework:
            parts.append(f"Test setup: {ctx.test_framework}")
        cfg = getattr(self, "sandbox_cfg", None)
        if cfg is not None and getattr(cfg, "services", None):
            svc = "; ".join(f"`{x.name}` ({x.image}) reachable at hostname `{x.name}`" for x in cfg.services)
            parts.append(f"Services running alongside the test: {svc}. Test environment variables: "
                         + (", ".join(f"{k}={v}" for k, v in cfg.env.items()) or "none") + ".")
        example = next(iter(ctx.tests.items()), None)
        if example:
            parts.append(f"Example existing test `{example[0]}`:\n```\n{example[1][:8000]}\n```")
        return "\n\n".join(parts)

    def _run(self, repo_dir: str, language: str, t: dict, *, cover: str | None = None,
             extra_files: dict[str, str] | None = None) -> RunResult:
        """Run test `t`. With `cover`, also record which lines of that file executed."""
        cfg = self.sandbox_cfg
        command, hook_files = (coverage.instrument(language, t["command"], cover) if cover else (t["command"], {}))
        files = {**hook_files, **(extra_files or {}), t["test_path"]: t["test_code"]}
        res = self.sandbox.run(repo_dir, language, command, files,
                               image=getattr(cfg, "image", None), timeout=getattr(cfg, "timeout", None),
                               services=getattr(cfg, "services", None), env=getattr(cfg, "env", None))
        if cover:
            res.coverage = coverage.executed(language, res.output, cover)
            res.output = coverage.strip(res.output)
        self.sandbox_seconds += res.duration
        return res

    def _check_fix(self, c: Candidate, head_dir: str, language: str) -> None:
        """Apply the suggested fix and rerun the test that proved the bug. A fix that doesn't
        make the test pass is not offered; one that does is labelled as checked."""
        v, t = c.verification, c.verification.get("test")
        if not (c.fix and t):
            return
        src = safe_read(head_dir, c.path)
        if src is None:
            return
        lines = src.split("\n")
        s, e = c.fix.start_line, c.fix.end_line
        if not (1 <= s <= e <= len(lines)):
            v["fix_check"] = "unknown"
            return
        patched = "\n".join(lines[: s - 1] + c.fix.replacement.rstrip("\n").split("\n") + lines[e:])
        try:
            res = self._run(head_dir, language, t, extra_files={c.path: patched})
        except Exception as ex:  # noqa: BLE001 - a fix check must never lose a confirmed bug
            v["fix_check"] = "unknown"
            v["fix_check_error"] = str(ex)
            return
        kind = classify(language, res)
        v["fix_check"] = {"pass": "passed", "fail": "failed"}.get(kind, "unknown")
        v["fix_check_output"] = res.output[-1500:]
        if kind == "fail":
            v["fix_rejected"] = c.fix.replacement
            c.fix = None

    def _execute(self, c: Candidate, ctx: ReviewContext, head_dir: str, base_dir: str | None, language: str) -> str:
        v = c.verification
        history: list[str] = []
        attempts = []
        missed = 0                 # passing tests that never ran the flagged lines
        double_checked = False
        probe = self._explore(c, ctx, head_dir, language) if self.explore else ""
        for attempt in range(self.max_repairs + 1 + (1 if self.double_check_refutations else 0)):
            self.check_cancelled()
            t = self._write_test(c, ctx, head_dir, history, probe=probe)
            if not t.get("testable"):
                v["untestable_reason"] = t.get("reason", "")
                return "untestable"
            orig = t.get("test_path", "")
            t["test_path"] = _safe_test_path(head_dir, orig, language)
            if orig and t["test_path"] != orig:
                t["command"] = t.get("command", "").replace(orig, t["test_path"])
            custom = getattr(self.sandbox_cfg, "test_command", None)
            if custom and t["test_path"]:
                t["command"] = custom.replace("{test_file}", t["test_path"])  # the repo's own way to run a test
            if not t["test_path"] or not t.get("command"):
                return "untestable"
            head = self._run(head_dir, language, t, cover=c.path)
            kind = classify(language, head)
            reached = coverage.reached(head.coverage, c.line, c.end_line)
            attempts.append({"test": t, "head": head.to_dict(), "head_class": kind, "reached": reached})
            v["attempts"] = attempts
            if kind == "infra":
                history.append(f"Test `{t['test_path']}`:\n```\n{t['test_code'][:6000]}\n```\n"
                               f"Command: {t['command']}\nExit {head.exit_code}. Output (tail):\n{head.output[-3000:]}"
                               + missing_module_hint(head.output, head_dir, language))
                continue
            if kind == "pass":
                if reached is False:
                    # Passing without running the code in question proves nothing about it.
                    missed += 1
                    v["uncovered_passes"] = missed
                    history.append(f"Test `{t['test_path']}`:\n```\n{t['test_code'][:6000]}\n```\n"
                                   f"It passed, but it never executed lines {c.line}-{c.end_line} of `{c.path}`, "
                                   "the code the claim is about, so it shows nothing either way. Write a test that "
                                   "drives execution through those lines with the failing scenario's inputs.")
                    continue
                if self.double_check_refutations and not double_checked:
                    double_checked = True
                    v["double_checked"] = True
                    history.append(f"Test `{t['test_path']}`:\n```\n{t['test_code'][:6000]}\n```\n"
                                   "It passed. Before the claim is dropped, write a second, different test that "
                                   "attacks it from another angle: boundary values, empty or unusual inputs, a "
                                   "different call path, or a property checked over many generated inputs.")
                    continue
                return "refuted"
            # Fails on HEAD. Differential run on BASE.
            base_kind, base = "n/a", None
            if base_dir:
                base = self._run(base_dir, language, t)
                base_kind = classify(language, base)
                attempts[-1].update(base=base.to_dict(), base_class=base_kind)
            verdict = self.judge.json_call(
                stage="judge", system=prompts.JUDGE_SYSTEM,
                user=(f"{_claim(c)}\n\nTest `{t['test_path']}`:\n```\n{t['test_code'][:10000]}\n```\n"
                      f"Expected manifestation: {t.get('bug_manifestation', '')}\n\n"
                      f"HEAD (PR code) exit={head.exit_code}:\n{head.output[-4000:]}\n\n"
                      + (f"BASE (before PR) exit={base.exit_code} [{base_kind}]:\n{base.output[-2500:]}\n\n" if base else
                         "BASE: not available\n\n")
                      + f"Code under test:\n{_numbered_file(head_dir, c.path, c.line, 120)}"),
                schema=prompts.JUDGE_SCHEMA, ledger=self.ledger, max_tokens=12000)
            attempts[-1]["judge"] = verdict
            if verdict["verdict"] == "confirmed":
                if base_kind == "fail" and verdict.get("introduced_by_pr") != "yes":
                    return "preexisting"
                v["test"] = t
                return "confirmed"
            if verdict["verdict"] == "not_demonstrated":
                return "refuted"
            history.append(f"Test `{t['test_path']}`:\n```\n{t['test_code'][:6000]}\n```\n"
                           f"A reviewer judged this test invalid: {verdict.get('explanation', '')}\n"
                           f"Output tail:\n{head.output[-2000:]}")
        return "inconclusive"

    def _explore(self, c: Candidate, ctx: ReviewContext, head_dir: str, language: str) -> str:
        """Optional probe: the model writes a short script that calls the suspected code and
        prints what happens; its real output then informs the test's expectations."""
        try:
            p = self.llm.json_call(
                stage="explore", system=prompts.EXPLORE_SYSTEM,
                user=f"{_claim(c)}\n\nSource of `{c.path}` (line-numbered):\n```\n{_numbered_file(head_dir, c.path, c.line)}\n```",
                user_prefix=self._shared_prefix(ctx), schema=prompts.EXPLORE_SCHEMA, ledger=self.ledger, max_tokens=8000)
        except LLMError:
            return ""
        if not (p.get("script") and p.get("command") and p.get("script_path")):
            return ""
        path = _safe_test_path(head_dir, p["script_path"], language)
        if not path:
            return ""
        res = self._run(head_dir, language, {"test_path": path, "test_code": p["script"],
                                             "command": p["command"].replace(p["script_path"], path)})
        c.verification["explore"] = {"script": p["script"][:4000], "output": res.output[-3000:], "exit": res.exit_code}
        return (f"A probe script was run against the PR code before writing the test.\nScript:\n```\n{p['script'][:3000]}\n```\n"
                f"Exit {res.exit_code}. Output:\n```\n{res.output[-2500:]}\n```\n"
                "Use what it shows about the real behaviour; the test must still assert the *correct* behaviour.")


_MISSING_RX = {
    "python": re.compile(r"No module named '([\w.]+)'"),
    "javascript": re.compile(r"Cannot find (?:module|package) '([^']+)'"),
    "typescript": re.compile(r"Cannot find (?:module|package) '([^']+)'"),
}
_PY_MANIFESTS = ("requirements.txt", "requirements-dev.txt", "requirements_dev.txt", "requirements-test.txt",
                 "test-requirements.txt", "pyproject.toml", "setup.cfg", "setup.py")


def declared_dependencies(repo_dir: str, language: str, limit: int = 2000) -> str:
    """The dependency declarations a test may rely on, read from the checkout (no execution)."""
    root = Path(repo_dir)
    found: list[str] = []
    if language == "python":
        names = list(_PY_MANIFESTS) + [f"{d}/{m}" for d in ("backend", "src", "app", "server")
                                       for m in ("requirements.txt", "pyproject.toml")]
    elif language in ("javascript", "typescript"):
        names = ["package.json"]
    else:
        return ""
    for name in names:
        text = safe_read(str(root), name, limit)
        if text and text.strip():
            found.append(f"`{name}`:\n{text.strip()[:limit]}")
    return "\n\n".join(found)[: limit * 2]


def missing_module_hint(output: str, repo_dir: str, language: str) -> str:
    """When a test fails only because it imported something that isn't installed, say so
    plainly and show what the project does declare, so the next attempt can use that."""
    rx = _MISSING_RX.get(language)
    m = rx.search(output or "") if rx else None
    if not m:
        return ""
    deps = declared_dependencies(repo_dir, language)
    hint = (f"\n\nThe test imported `{m.group(1)}`, which is not installed in the test environment. "
            "Use only the standard library, the test framework, and the project's declared dependencies "
            "(note that a package's import name can differ from its distribution name, e.g. "
            "`python-jose` is imported as `jose`). If the module that failed to import is the project's own "
            "code, import it the way the existing tests do.")
    if deps:
        hint += "\nDeclared dependencies:\n" + deps
    return hint


def _safe_test_path(repo_dir: str, path: str, language: str) -> str:
    path = os.path.normpath(path.strip().lstrip("/"))
    if path.startswith("..") or not path or path == ".":
        return ""
    p = Path(repo_dir) / path
    if p.exists():  # never overwrite an existing file
        stem, ext = os.path.splitext(path)
        if language == "go" and stem.endswith("_test"):
            path = f"{stem[:-5]}_sl{os.getpid() % 1000}_test{ext}"
        else:
            path = f"{stem}_sl{ext}"
    return path
