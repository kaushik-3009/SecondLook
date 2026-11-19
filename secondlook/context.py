"""Build the review context for a PR from a local checkout at the head SHA.

Context = annotated diff + the full bodies of touched functions + call sites
of those functions elsewhere in the repo + related tests + repo conventions.
Everything is budgeted in characters so huge PRs degrade gracefully (we
truncate *context*, never the diff of files we will comment on - files that
don't fit are listed as skipped).
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import diff as diffmod
from .repo_config import RepoConfig

LANG_BY_EXT = {
    ".py": "python", ".go": "go", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".ts": "typescript", ".tsx": "typescript", ".java": "java", ".rb": "ruby",
    ".rs": "rust", ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".kt": "kotlin", ".php": "php",
}

TEST_PATTERNS = [
    re.compile(r"(^|/)tests?/"), re.compile(r"(^|/)test_[^/]+\.py$"), re.compile(r"_test\.(py|go)$"),
    re.compile(r"\.(test|spec)\.[jt]sx?$"), re.compile(r"(^|/)__tests__/"), re.compile(r"(^|/)spec/"),
]


def language_of(path: str) -> str | None:
    return LANG_BY_EXT.get(os.path.splitext(path)[1].lower())


def safe_read(root: str, rel: str, limit: int | None = None) -> str | None:
    """Read a file of the PR checkout on the worker host, refusing symlinks and
    anything that resolves outside the checkout. A PR can add `x.py -> /proc/self/environ`
    or a link to the app's private key; without this, its contents would be pasted
    into LLM prompts (and potentially echoed into a public comment)."""
    base = os.path.realpath(root)
    p = os.path.join(base, rel)
    try:
        if os.path.islink(p) or any(os.path.islink(os.path.join(base, *rel.split("/")[:i]))
                                    for i in range(1, rel.count("/") + 1)):
            return None
        real = os.path.realpath(p)
        if not real.startswith(base + os.sep) or not os.path.isfile(real):
            return None
        with open(real, errors="replace") as fh:
            return fh.read(limit) if limit else fh.read()
    except OSError:
        return None


def is_test_path(path: str) -> bool:
    return any(p.search(path) for p in TEST_PATTERNS)


@dataclass
class Function:
    name: str
    path: str
    start: int
    end: int
    source: str
    before: str | None = None      # the same function on the base branch; "" = added by this PR
    before_start: int = 0


@dataclass
class ReviewContext:
    repo: str
    title: str
    body: str
    files: list[diffmod.FileDiff]
    skipped_files: list[str] = field(default_factory=list)
    functions: list[Function] = field(default_factory=list)
    callers: dict[str, list[str]] = field(default_factory=dict)
    tests: dict[str, str] = field(default_factory=dict)
    conventions: str = ""
    rules: list[dict] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    test_framework: str = ""

    def render(self) -> str:
        parts = [f"# Pull request in {self.repo}\nTitle: {self.title}\n"]
        if self.body:
            parts.append(f"Description:\n{self.body[:3000]}\n")
        parts.append("## Diff (new-file line numbers in the gutter)\n")
        parts.extend(f.annotated() for f in self.files)
        if self.skipped_files:
            parts.append("\n(Files not reviewed: " + ", ".join(self.skipped_files[:50]) + ")")
        if self.functions:
            parts.append("\n## Full source of functions touched by the diff\n")
            for fn in self.functions:
                parts.append(f"### {fn.path}:{fn.start}-{fn.end} `{fn.name}`\n```\n{_numbered(fn.source, fn.start)}\n```")
                if fn.before == "":
                    parts.append("(New in this pull request.)")
                elif fn.before:
                    parts.append(f"Before this pull request (base branch, its own line numbers):\n```\n"
                                 f"{_numbered(fn.before, fn.before_start)}\n```")
        if self.callers:
            parts.append("\n## Call sites of touched functions elsewhere in the repo\n")
            for name, sites in self.callers.items():
                parts.append(f"### `{name}`\n" + "\n".join(sites))
        if self.tests:
            parts.append("\n## Existing tests related to the changed code\n")
            for p, src in self.tests.items():
                parts.append(f"### {p}\n```\n{src}\n```")
        if self.test_framework:
            parts.append(f"\n## Test setup\n{self.test_framework}")
        if self.conventions:
            parts.append(f"\n## Repository conventions (from .secondlook.yml)\n{self.conventions}")
        if self.rules:
            parts.append("\n## Custom rules for this repository\n" + "\n".join(
                f"- [{r['id']}] ({r['severity']}) {r['description']}" for r in self.rules))
        return "\n".join(parts)


def _numbered(src: str, start: int) -> str:
    return "\n".join(f"{i:>5}  {l}" for i, l in enumerate(src.splitlines(), start))


# ---------------------------------------------------------------- functions
def python_functions(src: str) -> list[tuple[str, int, int]]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            out.append((node.name, start, node.end_lineno or node.lineno))
    return out


_BRACE_DEF = {
    "go": re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*[\[(]"),
    "javascript": re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?\s+([A-Za-z_$][\w$]*)"
        r"|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"
        r"|(?:static\s+|public\s+|private\s+|protected\s+|async\s+|get\s+|set\s+)*([A-Za-z_$][\w$]*)\s*\([^;]*\)\s*(?::\s*[^{]+)?\{\s*$)"
    ),
}
_BRACE_DEF["typescript"] = _BRACE_DEF["javascript"]
_BRACE_DEF["java"] = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|protected|private|static|final|synchronized|abstract|native|default)\s+)*"
    r"(?:<[^>]+>\s+)?[\w<>\[\],.?]+(?:\s*<[^>]*>)?\s+(\w+)\s*\([^;{]*\)\s*(?:throws\s+[\w., ]+)?\s*\{\s*$")
_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "function", "else", "do", "with", "new", "synchronized", "try"}


def brace_functions(src: str, lang: str) -> list[tuple[str, int, int]]:
    rx = _BRACE_DEF.get(lang)
    if not rx:
        return []
    lines = src.splitlines()
    out = []
    for i, line in enumerate(lines):
        m = rx.match(line)
        if not m:
            continue
        name = next((g for g in m.groups() if g), None)
        if not name or name in _KEYWORDS:
            continue
        depth, seen, end = 0, False, None
        for j in range(i, min(len(lines), i + 800)):
            stripped = re.sub(r"(\"(\\.|[^\"])*\"|'(\\.|[^'])*'|`[^`]*`|//.*$)", "", lines[j])
            depth += stripped.count("{") - stripped.count("}")
            if "{" in stripped:
                seen = True
            if seen and depth <= 0:
                end = j
                break
            if not seen and j > i + 5:
                break
        if end is not None:
            out.append((name, i + 1, end + 1))
    return out


def enclosing_functions(src: str, lang: str, lines: set[int]) -> list[tuple[str, int, int]]:
    defs = python_functions(src) if lang == "python" else brace_functions(src, lang)
    hits = {}
    for ln in lines:
        cands = [d for d in defs if d[1] <= ln <= d[2]]
        if cands:
            best = min(cands, key=lambda d: d[2] - d[1])  # innermost
            hits[(best[1], best[2])] = best
    return sorted(hits.values(), key=lambda d: d[1])


# ---------------------------------------------------------------- builder
def _git(repo_dir: str, *args: str, timeout: int = 30) -> str:
    try:
        return subprocess.run(["git", "-C", repo_dir, *args], capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return ""


def _base_version(base_dir: str, old_path: str | None, lang: str, name: str, near: int) -> tuple[str, int] | None:
    """The same-named function in the base version of the file: (source, start line).
    ("", 0) when the file existed but the function didn't; None when it can't be told."""
    if not old_path:
        return ("", 0)
    src = safe_read(base_dir, old_path)
    if src is None:
        return None
    defs = python_functions(src) if lang == "python" else brace_functions(src, lang)
    same = [d for d in defs if d[0] == name]
    if not same:
        return ("", 0)
    _, s, e = min(same, key=lambda d: abs(d[1] - near))
    if e - s > 300:
        e = s + 299
    return "\n".join(src.splitlines()[s - 1 : e]), s


def find_callers(repo_dir: str, name: str, exclude: tuple[str, int, int], limit: int = 8) -> list[str]:
    if len(name) < 3 or name in ("__init__", "main", "init", "New", "String", "Error", "constructor", "render"):
        return []
    out = _git(repo_dir, "grep", "-n", "-w", "-I", "--no-color", "-e", name, "--", ".")
    sites = []
    for line in out.splitlines():
        try:
            path, ln, text = line.split(":", 2)
        except ValueError:
            continue
        ln = int(ln)
        if path == exclude[0] and exclude[1] <= ln <= exclude[2]:
            continue
        if language_of(path) is None:
            continue
        sites.append(f"{path}:{ln}: {text.strip()[:200]}")
        if len(sites) >= limit:
            break
    return sites


def related_tests(repo_dir: str, src_path: str, names: list[str], max_files: int = 3) -> list[str]:
    stem = Path(src_path).stem
    all_files = _git(repo_dir, "ls-files").splitlines()
    tests = [f for f in all_files if is_test_path(f) and language_of(f)]
    scored = []
    for t in tests:
        tstem = Path(t).name
        score = 0
        if stem and (f"test_{stem}." in tstem or f"{stem}_test." in tstem or tstem.startswith(f"{stem}.test.")
                     or tstem.startswith(f"{stem}.spec.")):
            score += 10
        if Path(t).parent == Path(src_path).parent:
            score += 2
        if score:
            scored.append((score, t))
    if names and len(scored) < max_files:
        pattern = "|".join(re.escape(n) for n in names[:10] if len(n) >= 3)
        if pattern:
            out = _git(repo_dir, "grep", "-l", "-E", "-I", f"\\b({pattern})\\b", "--", *tests[:2000]) if tests else ""
            for t in out.splitlines():
                scored.append((1, t))
    seen, result = set(), []
    for _, t in sorted(scored, key=lambda x: (-x[0], x[1])):
        if t not in seen:
            seen.add(t)
            result.append(t)
    return result[:max_files]


def detect_test_framework(repo_dir: str) -> str:
    p = Path(repo_dir)
    notes = []
    if (p / "go.mod").exists():
        notes.append("Go module; tests use `go test` (*_test.go files, package-level tests).")
    if (p / "package.json").exists():
        try:
            import json
            pkg = json.loads(safe_read(repo_dir, "package.json") or "{}")
            deps = {**pkg.get("devDependencies", {}), **pkg.get("dependencies", {})}
            fw = [f for f in ("jest", "vitest", "mocha", "ava", "tap", "node:test") if f in deps]
            notes.append(f"Node package `{pkg.get('name')}`; test script: `{pkg.get('scripts', {}).get('test', '')}`; frameworks: {fw or 'unknown'}; type={pkg.get('type', 'commonjs')}.")
        except Exception:
            notes.append("Node package (package.json unreadable).")
    if any((p / f).exists() for f in ("pyproject.toml", "setup.py", "setup.cfg")):
        notes.append("Python project; tests use pytest.")
    return " ".join(notes)


def build(
    repo_dir: str,
    repo: str,
    title: str,
    body: str,
    diff_text: str,
    cfg: RepoConfig,
    *,
    repo_context: bool = True,
    budget_chars: int = 150_000,
    base_dir: str | None = None,
) -> ReviewContext:
    files = diffmod.parse(diff_text)
    reviewed, skipped = [], []
    used = 0
    for f in files:
        if f.deleted or f.is_binary or f.is_symlink or not f.hunks or cfg.ignored(f.path) or language_of(f.path) is None:
            skipped.append(f.path)
            continue
        size = len(f.annotated())
        if used + size > budget_chars * 0.6:
            skipped.append(f.path)
            continue
        used += size
        reviewed.append(f)

    ctx = ReviewContext(repo=repo, title=title, body=body or "", files=reviewed, skipped_files=skipped,
                        conventions=cfg.conventions,
                        languages=sorted({language_of(f.path) for f in reviewed if language_of(f.path)}))
    rules = {}
    for f in reviewed:
        for r in cfg.rules_for(f.path):
            rules[r.id] = {"id": r.id, "severity": r.severity, "description": r.description}
    ctx.rules = list(rules.values())
    if not repo_context:
        return ctx

    ctx.test_framework = detect_test_framework(repo_dir)
    names: list[str] = []
    for f in reviewed:
        src = safe_read(repo_dir, f.path)
        if src is None:
            continue
        lang = language_of(f.path) or ""
        touched = f.added_lines or f.commentable_lines
        for name, s, e in enclosing_functions(src, lang, touched):
            body_src = "\n".join(src.splitlines()[s - 1 : e])
            if e - s > 300:  # giant function: keep the window around the change
                body_src = "\n".join(src.splitlines()[s - 1 : s + 299])
                e = s + 299
            if used + len(body_src) > budget_chars * 0.8:
                break
            used += len(body_src) + 100
            fn = Function(name, f.path, s, e, body_src)
            if base_dir:
                before = _base_version(base_dir, f.old_path, lang, name, s)
                if before is not None and before[0] != body_src and used + len(before[0]) <= budget_chars * 0.8:
                    fn.before, fn.before_start = before
                    used += len(before[0]) + 80
            ctx.functions.append(fn)
            names.append(name)
            sites = find_callers(repo_dir, name, (f.path, s, e))
            if sites:
                ctx.callers[name] = sites
                used += sum(len(x) for x in sites)
    for f in reviewed:
        if is_test_path(f.path):
            continue
        for t in related_tests(repo_dir, f.path, names):
            if t in ctx.tests or any(t == r.path for r in reviewed):
                continue
            src = (safe_read(repo_dir, t, 12_000) or "")
            if used + len(src) > budget_chars:
                break
            used += len(src)
            ctx.tests[t] = src
    return ctx
