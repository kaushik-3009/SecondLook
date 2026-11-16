#!/usr/bin/env python3
"""Mine a synthetic pull-request benchmark from real open-source history.

Two kinds of instances are produced:

* ``bug``   -- "revert the fix": for a bug-fix commit F with parent P, the PR
               goes from base = P + (source-file part of F) to head = P, i.e.
               the PR diff re-introduces the bug.  The fix's test-file changes
               are kept aside as a hidden oracle (``hidden_test_patch``).
               Ground truth = the head-side (P-side) lines the fix touched.
* ``clean`` -- an ordinary feature / refactor commit C with parent P, PR goes
               from base = P to head = C.  Ground truth is empty.

Only the Python standard library and the ``git`` CLI are used.  Given the same
repository HEADs and options, the output file is byte-for-byte identical.

Repositories are cloned (bare, full history) into
``${SECONDLOOK_CACHE:-~/.cache/secondlook}/repos/<owner>__<name>``.

Example::

    python bench/mine.py                      # mine all default repos
    python bench/mine.py --repos pallets/click,spf13/cobra --per-repo 6 \
        --out /tmp/bench
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as _dt
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# --------------------------------------------------------------------------
# Repository catalogue
# --------------------------------------------------------------------------

# language group -> list of (repo, extra path-exclude regex or None)
DEFAULT_REPOS: dict[str, list[tuple[str, str | None]]] = {
    "python": [
        ("pallets/click", None),
        ("python-attrs/attrs", None),
        ("more-itertools/more-itertools", None),
        ("dateutil/dateutil", r"(^|/)zoneinfo/"),
        ("marshmallow-code/marshmallow", None),
        ("pytoolz/toolz", r"(^|/)bench/"),
        ("jd/tenacity", None),
        ("Delgan/loguru", None),
        ("pallets/werkzeug", r"(^|/)(debug/shared|examples)/"),
    ],
    "js": [
        ("expressjs/express", None),
        ("yargs/yargs", None),
        ("sindresorhus/ky", None),
        ("lodash/lodash", r"(^|/)(fp|perf|lib)/|(^|/)lodash\.(min|core)\.js$"),
        ("date-fns/date-fns", r"(^|/)(locale|fp|_lib/test|docs|scripts|examples|tmp)/"),
        ("chalk/chalk", None),
        # mde/ejs history also contains the unrelated Geddy framework: only take EJS proper.
        ("mde/ejs", r"^(?!lib/(ejs|utils)\.js$)"),
        ("validatorjs/validator.js", r"^validator(\.min)?\.js$|^(lib|es)/"),
        ("jshttp/cookie", None),
    ],
    "go": [
        ("spf13/cobra", None),
        ("spf13/pflag", None),
        ("gorilla/mux", None),
        ("go-chi/chi", None),
        ("urfave/cli", r"(^|/)autocomplete/"),
        ("stretchr/testify", r"(^|/)_codegen/|_forward\.go$|_format\.go$"),
        ("BurntSushi/toml", r"(^|/)internal/toml-test/"),
        ("Masterminds/semver", None),
        ("gin-gonic/gin", None),
    ],
}

LANG_PREFIX = {"python": "py", "javascript": "js", "typescript": "ts", "go": "go"}

SRC_EXT = {
    "python": (".py",),
    "js": (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx"),
    "go": (".go",),
}

# --------------------------------------------------------------------------
# Filters
# --------------------------------------------------------------------------

FILTERS = {
    "bug_src_files": [1, 3],
    "bug_src_lines": [1, 40],
    "bug_pure_insertion_max_added": 12,
    "clean_src_files": [1, 4],
    "clean_src_lines": [3, 80],
    "max_test_patch_lines": 600,
    "default_per_repo": 12,
    "bug_share_per_repo": "ceil(2/3 * per_repo)",
    "default_max_commits": 5000,
}

FIX_RE = re.compile(
    r"\b(fix(es|ed|ing)?|hotfix|bug(s|fix)?|crash(es|ed|ing)?|incorrect(ly)?|wrong(ly)?|"
    r"regression|off[- ]by[- ]one|panic(s|ked|king)?|nil|null pointer|nil pointer|race|"
    r"leak(s|ing)?|broken|corrupt(s|ed|ion)?|erroneous(ly)?|mistaken(ly)?|"
    r"resolve[sd]? (an? )?(issue|problem)|infinite loop|deadlock|overflow|"
    r"error when|fails? (to|when|on|if|with)|failing|does ?n[o']t work|"
    r"not working|should ?n[o']t|ignored|properly|correctly)\b",
    re.I,
)
EXCLUDE_RE = re.compile(
    r"\b(docs?|documentation|readme|typos?|spelling|grammar|lint(s|er|ing)?|flake8|ruff|"
    r"\w*lint\w*|complaints|nits?|xo|prettier|black|isort|gofmt|golangci|vet|staticcheck|"
    r"ci|travis|appveyor|circleci|github actions|workflows?|"
    r"bump(ed|s)?|deps|dependenc(y|ies)|dependabot|renovate|upgrade|"
    r"release|changelog|changes\.rst|history\.md|version bump|bump version|"
    r"license|copyright|whitespace|formatting|code style|style|function name|"
    r"revert(s|ed)?|merge|wip|benchmarks?|examples?|"
    r"type hints?|typings?|typehints?|mypy|pyright|annotations?|tsd|\.d\.ts|"
    r"flaky|tests? only|test suite|coverage|tox|nox|setup\.py|pyproject|"
    r"package\.json|go\.mod|go\.sum|build|compile warnings?|deprecat(e|ed|ion|ions)|"
    r"comments?|pep ?-?8|long lines?|line length|indent(ation)?|imports?|warnings?|"
    r"(fix(es|ed|ing)?|failing|broken|flaky) (the |some |a |failing |broken )*(unit )?tests?|"
    r"tests? (pass|fail)(es|ing)?|small fixes|minor fixes|various fixes|checks|perf(ormance)?|kludge|hack|python ?2|py2)\b",
    re.I,
)
CONVENTIONAL_PREFIX_RE = re.compile(r"^\s*(\[[^\]]*\]\s*)?([a-z]+)(\([^)]*\))?!?:\s*", re.I)
EXCLUDED_CONVENTIONAL = {"docs", "doc", "ci", "chore", "test", "tests", "build", "style",
                         "deps", "release", "revert", "lint", "types", "typing", "bench"}
CLEAN_RE = re.compile(
    r"^(feat(ure)?|add(s|ed|ing)?|support(s|ed)?|refactor(s|ed|ing)?|improve(s|d|ment)?|"
    r"allow(s|ed)?|implement(s|ed)?|introduce(s|d)?|enable(s|d)?|expose(s|d)?|"
    r"extend(s|ed)?|new|optimi[sz]e(s|d)?|perf|simplif(y|ies|ied)|make|"
    r"rename(s|d)?|move(s|d)?|enhance(s|d|ment)?|accept(s|ed)?|use|let|provide(s|d)?|"
    r"cleanup|clean up|speed up|reduce|replace(s|d)?|split|extract(s|ed)?|"
    r"rewrite|rework(s|ed)?|cache|avoid|update(s|d)?)\b",
    re.I,
)

# clean commits about tests / tooling are not interesting "clean PRs"
CLEAN_SKIP_RE = re.compile(r"\b(tests?|testing|ci|environment|fuzz(ing)?|phantomjs|karma|webpack|"
                           r"babel|tooling|script|todo)\b", re.I)

TEST_PATTERNS = {
    "python": re.compile(
        r"(^|/)(tests?|testing|testsuite|typing_tests)/|(^|/)test_[^/]*\.py$|_tests?\.py$|(^|/)conftest\.py$"
    ),
    "js": re.compile(
        r"(^|/)(tests?|__tests__|spec|specs|test-d|fixtures)/|\.(test|spec|test-d)\.[cm]?[jt]sx?$|"
        r"(^|/)tests?([A-Z_-][^/]*)?\.[cm]?[jt]sx?$"
    ),
    "go": re.compile(r"_test\.go$|(^|/)testdata/"),
}

NON_SOURCE_RE = re.compile(
    r"(^|/)(docs?|examples?|_examples|example|benchmarks?|bench|scripts?|tools|vendor|"
    r"node_modules|dist|build|coverage|site|website|\.github|\.circleci|"
    r"third_party|thirdparty|artwork|media)/|"
    r"[.-]min\.js$|\.d\.ts$|\.bundle\.js$|(^|/)(setup|noxfile|fabfile|tasks|conftest|_version|version)\.py$|"
    r"(^|/)(gulpfile|gruntfile|jakefile|karma\.conf|webpack\.config|rollup\.config|"
    r"babel\.config|jest\.config|vite\.config|vitest\.config|\.eslintrc|eslint\.config)\.[cm]?[jt]s$|"
    r"(^|/)(karma|webpack|rollup|babel|jest|gulp|grunt)([.-][\w-]+)?\.[cm]?[jt]s$|"
    r"\.pb\.go$|_gen\.go$|(^|/)fuzz\.go$|zz_generated|(^|/)doc\.go$",
    re.I,
)
GENERATED_MARK_RE = re.compile(r"Code generated .* DO NOT EDIT|@generated|DO NOT EDIT", re.I)

COMMENT_LINE_RE = {
    "python": re.compile(r"^\s*(#.*)?$"),
    "js": re.compile(r"^\s*(//.*|/\*.*|\*.*|\*/.*)?$"),
    "go": re.compile(r"^\s*(//.*|/\*.*|\*.*|\*/.*)?$"),
}

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
NAME_RES = [
    re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\("),
    re.compile(r"^\s*class\s+([A-Za-z_]\w*)\s*[(:{]"),
    re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)"),
    re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*="),
    re.compile(r"^\s*(?:[\w$.]+\.)?(?:prototype\.)?([A-Za-z_$][\w$]*)\s*=\s*function"),
    re.compile(r"^\s*(?:static\s+|async\s+|get\s+|set\s+)*([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{"),
]

GITATTRIBUTES = "*.py diff=python\n*.go diff=golang\n"


# --------------------------------------------------------------------------
# git helpers
# --------------------------------------------------------------------------

class GitError(RuntimeError):
    pass


def cache_root() -> Path:
    base = os.environ.get("SECONDLOOK_CACHE") or os.path.join(Path.home(), ".cache", "secondlook")
    return Path(base).expanduser()


def attributes_file() -> Path:
    p = cache_root() / "mine.gitattributes"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists() or p.read_text() != GITATTRIBUTES:
        p.write_text(GITATTRIBUTES)
    return p


def git(repo: Path, *args: str, input: bytes | None = None, env: dict | None = None,
        check: bool = True) -> bytes:
    cmd = ["git", "-C", str(repo), "-c", f"core.attributesFile={attributes_file()}",
           "-c", "core.quotePath=false", "-c", "diff.noprefix=false", "-c", "color.ui=false",
           *args]
    full_env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    if env:
        full_env.update(env)
    res = subprocess.run(cmd, input=input, capture_output=True, env=full_env)
    if check and res.returncode != 0:
        raise GitError(f"{' '.join(cmd[3:])}: {res.stderr.decode(errors='replace').strip()}")
    return res.stdout


def gits(repo: Path, *args: str, **kw) -> str:
    return git(repo, *args, **kw).decode("utf-8", errors="replace")


def ensure_repo(name: str, fetch: bool) -> Path:
    dest = cache_root() / "repos" / name.replace("/", "__")
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://github.com/{name}.git"
        print(f"[clone] {name}", file=sys.stderr)
        subprocess.run(["git", "clone", "--quiet", "--bare", url, str(dest)], check=True,
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    elif fetch:
        print(f"[fetch] {name}", file=sys.stderr)
        git(dest, "fetch", "--quiet", "origin", "+refs/heads/*:refs/heads/*")
    return dest


DIFF_OPTS = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--src-prefix=a/",
             "--dst-prefix=b/")


def diff(repo: Path, a: str, b: str, paths: list[str], unified: int = 3, binary: bool = False) -> str:
    if not paths:
        return ""
    args = ["diff", *DIFF_OPTS, f"-U{unified}"]
    if binary:
        args.append("--binary")
    return gits(repo, *args, a, b, "--", *paths)


def apply_check(repo: Path, tree_ish: str, patch: str, reverse: bool) -> bool:
    """`git apply --check` of ``patch`` against ``tree_ish`` without a worktree."""
    if not patch:
        return True
    with tempfile.TemporaryDirectory(prefix="slmine-") as td:
        env = {"GIT_INDEX_FILE": os.path.join(td, "index")}
        try:
            git(repo, "read-tree", tree_ish, env=env)
            args = ["apply", "--cached", "--check"]
            if reverse:
                args.append("-R")
            git(repo, *args, input=patch.encode("utf-8", errors="surrogateescape"), env=env)
            return True
        except GitError:
            return False


# --------------------------------------------------------------------------
# Commit parsing / classification
# --------------------------------------------------------------------------

@dataclass
class FileStat:
    path: str
    added: int
    removed: int
    binary: bool


@dataclass
class Commit:
    sha: str
    parents: list[str]
    message: str
    files: list[FileStat] = field(default_factory=list)

    @property
    def subject(self) -> str:
        return self.message.strip().splitlines()[0] if self.message.strip() else ""


def list_commits(repo: Path, head: str, max_commits: int) -> list[Commit]:
    out = gits(repo, "log", "--no-merges", "--no-renames", f"-n{max_commits}",
               "--format=%x01%H %P%x02%B%x03", "--numstat", head)
    commits = []
    for chunk in out.split("\x01")[1:]:
        hdr, _, rest = chunk.partition("\x02")
        msg, _, stats = rest.partition("\x03")
        ids = hdr.split()
        c = Commit(sha=ids[0], parents=ids[1:], message=msg.strip())
        for line in stats.strip().splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            a, r, p = parts
            binary = a == "-"
            c.files.append(FileStat(p, 0 if binary else int(a), 0 if binary else int(r), binary))
        commits.append(c)
    return commits


@dataclass
class RepoCfg:
    name: str
    group: str  # python | js | go
    exclude: re.Pattern | None


def classify_path(cfg: RepoCfg, path: str) -> str:
    """Return 'test', 'source' or 'other'."""
    if path.startswith('"'):
        return "other"
    if TEST_PATTERNS[cfg.group].search(path):
        return "test"
    if not path.endswith(SRC_EXT[cfg.group]):
        return "other"
    if NON_SOURCE_RE.search(path) or (cfg.exclude and cfg.exclude.search(path)):
        return "other"
    return "source"


def strip_conventional(subject: str) -> tuple[str | None, str]:
    m = CONVENTIONAL_PREFIX_RE.match(subject)
    if m and len(m.group(2)) <= 10:
        return m.group(2).lower(), subject[m.end():]
    return None, subject


def message_kind(msg: str) -> str | None:
    subject = msg.strip().splitlines()[0] if msg.strip() else ""
    prefix, rest = strip_conventional(subject)
    if prefix in EXCLUDED_CONVENTIONAL:
        return None
    if prefix in {"feat", "refactor", "perf"} and FIX_RE.search(rest):
        return None  # e.g. "feat: nil version equality" -- ambiguous
    if EXCLUDE_RE.search(subject):
        return None
    if prefix == "fix" or FIX_RE.search(subject):
        return "bug"
    if FIX_RE.search(msg):
        return None  # body talks about fixing something: ambiguous, skip for both kinds
    if CLEAN_SKIP_RE.search(subject):
        return None
    if prefix in {"feat", "refactor", "perf"} or CLEAN_RE.search(rest.strip()):
        return "clean"
    return None


def detect_language(group: str, paths: list[str]) -> str:
    if group == "js":
        return "typescript" if any(p.endswith((".ts", ".mts", ".cts", ".tsx")) for p in paths) \
            else "javascript"
    return group


# --------------------------------------------------------------------------
# Diff analysis
# --------------------------------------------------------------------------

def parse_u0(patch: str) -> dict[str, list[tuple[int, int, int, int, str]]]:
    """Map path -> list of (old_start, old_len, new_start, new_len, funcctx)."""
    res: dict[str, list] = {}
    cur = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            cur = None
        elif line.startswith("--- "):
            pass
        elif line.startswith("+++ "):
            p = line[4:]
            cur = p[2:] if p.startswith("b/") else p
            res.setdefault(cur, [])
        elif line.startswith("@@") and cur is not None:
            m = HUNK_RE.match(line)
            if m:
                os_, ol, ns, nl, ctx = m.groups()
                res[cur].append((int(os_), 1 if ol is None else int(ol),
                                 int(ns), 1 if nl is None else int(nl), ctx or ""))
    return res


def changed_code_lines(patch: str, group: str) -> int:
    """Count +/- lines in a patch that are not blank or comment-only."""
    rx = COMMENT_LINE_RE[group]
    n = 0
    for line in patch.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line[:1] in "+-" and not rx.match(line[1:]):
            n += 1
    return n


def count_lines(repo: Path, rev: str, path: str) -> int:
    data = git(repo, "cat-file", "blob", f"{rev}:{path}")
    return data.count(b"\n") + (0 if data.endswith(b"\n") or not data else 1)


def looks_generated(repo: Path, rev: str, path: str) -> bool:
    try:
        head = git(repo, "cat-file", "blob", f"{rev}:{path}")[:600].decode("utf-8", "replace")
    except GitError:
        return False
    return bool(GENERATED_MARK_RE.search(head))


def func_name(ctx: str) -> str | None:
    for rx in NAME_RES:
        m = rx.match(ctx)
        if m and m.group(1) not in {"if", "for", "while", "switch", "return", "function", "catch"}:
            return m.group(1)
    return None


TITLE_FUNC = ["Refactor {name}", "Update {name} in {base}", "Simplify {name}",
              "Tweak {name} implementation", "Clean up {name}", "Adjust {name} in {base}"]
TITLE_FILE = ["Update {base}", "Clean up {base}", "Refactor {base}", "Minor changes to {base}"]
TITLE_MULTI = ["Update {a} and {b}", "Refactor {a} and {b}", "Touch up {area} code"]


def neutral_title(sha: str, hunks: dict[str, list], paths: list[str]) -> str:
    h = int(hashlib.sha1(sha.encode()).hexdigest(), 16)
    bases = [os.path.basename(p) for p in paths]
    if len(set(bases)) < len(bases):
        bases = ["/".join(p.split("/")[-2:]) for p in paths]
    if len(paths) == 1:
        names = [n for n in (func_name(x[4]) for x in hunks.get(paths[0], [])) if n]
        if names:
            return TITLE_FUNC[h % len(TITLE_FUNC)].format(name=names[0], base=bases[0])
        return TITLE_FILE[h % len(TITLE_FILE)].format(base=bases[0])
    area = os.path.basename(os.path.dirname(paths[0])) or os.path.splitext(bases[0])[0]
    return TITLE_MULTI[h % len(TITLE_MULTI)].format(a=bases[0], b=bases[1], area=area)


# --------------------------------------------------------------------------
# Instance building
# --------------------------------------------------------------------------

def make_id(language: str, repo: str, sha: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]", "-", repo.split("/")[1])
    return f"{LANG_PREFIX[language]}-{name}-{sha[:7]}"


def build_bug(repo: Path, cfg: RepoCfg, c: Commit, partition: dict) -> tuple[dict | None, str]:
    src, tests = partition["source"], partition["test"]
    F, P = c.sha, c.parents[0]
    paths = [f.path for f in src]
    # Every source file must be modified (exists in both P and F).
    present = gits(repo, "ls-tree", "--name-only", P, "--", *paths).split("\n")
    present_f = gits(repo, "ls-tree", "--name-only", F, "--", *paths).split("\n")
    if any(p not in present or p not in present_f for p in paths):
        return None, "src add/delete"
    if any(looks_generated(repo, P, p) for p in paths):
        return None, "generated"
    u0 = diff(repo, P, F, paths, unified=0)
    if changed_code_lines(u0, cfg.group) == 0:
        return None, "comment-only"
    hunks = parse_u0(u0)
    total_added = sum(f.added for f in src)
    total_removed = sum(f.removed for f in src)
    if total_removed == 0 and total_added > FILTERS["bug_pure_insertion_max_added"]:
        return None, "large pure insertion"
    gt = []
    for p in paths:
        nlines = count_lines(repo, P, p)
        lines: set[int] = set()
        for os_, ol, _ns, _nl, _ctx in hunks.get(p, []):
            if ol > 0:
                lines.update(range(os_, os_ + ol))
            else:  # pure insertion after P line os_
                lines.update(x for x in (os_, os_ + 1) if 1 <= x <= nlines)
        if lines:
            gt.append({"path": p, "lines": sorted(lines)})
    if not gt:
        return None, "no ground truth"
    pr_diff = diff(repo, F, P, paths, unified=3)  # base(F src) -> head(P)
    if not pr_diff.strip():
        return None, "empty diff"
    test_paths = [f.path for f in tests]
    test_patch = diff(repo, P, F, test_paths, unified=3, binary=True) if test_paths else ""
    if test_patch.count("\n") > FILTERS["max_test_patch_lines"]:
        return None, "test patch too large"
    if not apply_check(repo, P, pr_diff, reverse=True):
        return None, "reverse apply failed"
    if test_patch and not apply_check(repo, P, test_patch, reverse=False):
        return None, "test patch apply failed"
    language = detect_language(cfg.group, paths)
    return {
        "id": make_id(language, cfg.name, F),
        "kind": "bug",
        "language": language,
        "repo": cfg.name,
        "repo_url": f"https://github.com/{cfg.name}",
        "head_sha": P,
        "parent_sha": P,
        "source_sha": F,
        "title": neutral_title(F, parse_u0(diff(repo, F, P, paths, unified=0)), paths),
        "diff": pr_diff,
        "ground_truth": gt,
        "hidden_test_patch": test_patch,
        "source_message": c.message,
        "stats": {"src_lines_changed": total_added + total_removed, "files": len(paths)},
    }, "ok"


def build_clean(repo: Path, cfg: RepoCfg, c: Commit, partition: dict) -> tuple[dict | None, str]:
    src, tests = partition["source"], partition["test"]
    C, P = c.sha, c.parents[0]
    paths = [f.path for f in src]
    if any(looks_generated(repo, C, p) for p in paths
           if p in gits(repo, "ls-tree", "--name-only", C, "--", p).split("\n")):
        return None, "generated"
    u0 = diff(repo, P, C, paths, unified=0)
    if changed_code_lines(u0, cfg.group) < 2:
        return None, "comment-only"
    all_paths = paths + [f.path for f in tests if not f.binary]
    pr_diff = diff(repo, P, C, sorted(all_paths), unified=3)
    if not pr_diff.strip():
        return None, "empty diff"
    if not apply_check(repo, C, pr_diff, reverse=True):
        return None, "reverse apply failed"
    language = detect_language(cfg.group, paths)
    return {
        "id": make_id(language, cfg.name, C),
        "kind": "clean",
        "language": language,
        "repo": cfg.name,
        "repo_url": f"https://github.com/{cfg.name}",
        "head_sha": C,
        "parent_sha": P,
        "source_sha": C,
        "title": c.subject,
        "diff": pr_diff,
        "ground_truth": [],
        "hidden_test_patch": "",
        "source_message": c.message,
        "stats": {"src_lines_changed": sum(f.added + f.removed for f in src), "files": len(paths)},
    }, "ok"


def candidate(cfg: RepoCfg, c: Commit) -> tuple[str, dict] | None:
    if len(c.parents) != 1 or not c.files:
        return None
    kind = message_kind(c.message)
    if kind is None:
        return None
    part: dict[str, list[FileStat]] = {"source": [], "test": [], "other": []}
    for f in c.files:
        part[classify_path(cfg, f.path)].append(f)
    src = part["source"]
    if any(f.binary for f in src):
        return None
    nlines = sum(f.added + f.removed for f in src)
    if kind == "bug":
        lo, hi = FILTERS["bug_src_files"]
        llo, lhi = FILTERS["bug_src_lines"]
    else:
        lo, hi = FILTERS["clean_src_files"]
        llo, lhi = FILTERS["clean_src_lines"]
    if not (lo <= len(src) <= hi and llo <= nlines <= lhi):
        return None
    return kind, part


def mine_repo(cfg: RepoCfg, args) -> dict:
    repo = ensure_repo(cfg.name, args.fetch)
    head = gits(repo, "rev-parse", "HEAD").strip()
    commits = list_commits(repo, head, args.max_commits)
    cands: dict[str, list] = {"bug": [], "clean": []}
    for c in commits:
        r = candidate(cfg, c)
        if r:
            cands[r[0]].append((c, r[1]))
    n_bug = -(-args.per_repo * 2 // 3)
    quota = {"bug": n_bug, "clean": args.per_repo - n_bug}
    selected, reasons = [], {}
    for kind in ("bug", "clean"):
        lst = sorted(cands[kind], key=lambda x: x[0].sha)
        random.Random(f"{args.seed}:{cfg.name}:{kind}").shuffle(lst)
        if kind == "bug":  # prefer fixes that also touched tests (stable sort keeps shuffle)
            lst.sort(key=lambda x: 0 if x[1]["test"] else 1)
        got = 0
        for c, part in lst:
            if got >= quota[kind]:
                break
            builder = build_bug if kind == "bug" else build_clean
            try:
                inst, why = builder(repo, cfg, c, part)
            except GitError as e:
                inst, why = None, f"git error: {str(e)[:80]}"
            reasons[why] = reasons.get(why, 0) + 1
            if inst:
                selected.append(inst)
                got += 1
    print(f"[mine] {cfg.name}: {len(commits)} commits, candidates bug={len(cands['bug'])} "
          f"clean={len(cands['clean'])}, selected "
          f"bug={sum(i['kind'] == 'bug' for i in selected)} "
          f"clean={sum(i['kind'] == 'clean' for i in selected)} {reasons}", file=sys.stderr)
    return {"repo": cfg.name, "group": cfg.group, "head": head, "instances": selected,
            "candidates": {k: len(v) for k, v in cands.items()},
            "commits_scanned": len(commits)}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="Mine synthetic bug/clean pull requests from open-source git history "
                    "into bench/data/instances.jsonl (+ manifest.json).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("--repos", default="",
                    help="comma-separated owner/name list to mine (default: built-in list of "
                         f"{sum(len(v) for v in DEFAULT_REPOS.values())} Python/JS/TS/Go repos). "
                         "Unknown repos need a language: owner/name=python|js|go")
    ap.add_argument("--per-repo", type=int, default=FILTERS["default_per_repo"],
                    help="max instances per repo (2/3 bug, 1/3 clean, rounded in favour of bug)")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "data"),
                    help="output directory for instances.jsonl and manifest.json")
    ap.add_argument("--seed", type=int, default=1337, help="seed for candidate sampling")
    ap.add_argument("--max-commits", type=int, default=FILTERS["default_max_commits"],
                    help="scan at most this many most-recent non-merge commits per repo")
    ap.add_argument("--fetch", action="store_true",
                    help="fetch existing cached clones before mining (changes HEADs!)")
    ap.add_argument("--jobs", type=int, default=6, help="repos mined in parallel")
    return ap.parse_args(argv)


def resolve_repos(spec: str) -> list[RepoCfg]:
    known = {name: (group, ex) for group, lst in DEFAULT_REPOS.items() for name, ex in lst}
    if not spec:
        return [RepoCfg(n, g, re.compile(ex) if ex else None)
                for g, lst in DEFAULT_REPOS.items() for n, ex in lst]
    out = []
    for item in [s.strip() for s in spec.split(",") if s.strip()]:
        name, _, group = item.partition("=")
        if name in known:
            g, ex = known[name]
            out.append(RepoCfg(name, group or g, re.compile(ex) if ex else None))
        elif group in SRC_EXT:
            out.append(RepoCfg(name, group, None))
        else:
            raise SystemExit(f"unknown repo {name!r}: specify language as {name}=python|js|go")
    return out


def main(argv=None) -> int:
    args = parse_args(argv)
    repos = resolve_repos(args.repos)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as ex:
        results = list(ex.map(lambda cfg: mine_repo(cfg, args), repos))

    instances = sorted((i for r in results for i in r["instances"]), key=lambda i: i["id"])
    ids = [i["id"] for i in instances]
    assert len(ids) == len(set(ids)), "duplicate instance ids"
    with open(out_dir / "instances.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for inst in instances:
            fh.write(json.dumps(inst, ensure_ascii=False, sort_keys=False) + "\n")

    counts: dict[str, dict[str, int]] = {}
    for i in instances:
        counts.setdefault(i["language"], {"bug": 0, "clean": 0})[i["kind"]] += 1
    group_counts: dict[str, dict[str, int]] = {}
    for r in results:
        gc = group_counts.setdefault(r["group"], {"bug": 0, "clean": 0})
        for i in r["instances"]:
            gc[i["kind"]] += 1
    cmd = "python bench/mine.py" + "".join(f" {a}" for a in (argv if argv is not None else sys.argv[1:]))
    manifest = {
        "generated": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "command": cmd,
        "options": {"per_repo": args.per_repo, "seed": args.seed, "max_commits": args.max_commits,
                    "repos": args.repos or "default"},
        "git_version": subprocess.run(["git", "--version"], capture_output=True,
                                      text=True).stdout.strip(),
        "cache_dir": "${SECONDLOOK_CACHE:-~/.cache/secondlook}/repos/<owner>__<name> (bare clones)",
        "filters": {
            **FILTERS,
            "fix_regex": FIX_RE.pattern,
            "exclude_regex": EXCLUDE_RE.pattern,
            "clean_regex": CLEAN_RE.pattern,
            "excluded_conventional_prefixes": sorted(EXCLUDED_CONVENTIONAL),
            "test_path_regex": {k: v.pattern for k, v in TEST_PATTERNS.items()},
            "non_source_regex": NON_SOURCE_RE.pattern,
            "source_extensions": SRC_EXT,
        },
        "repos": [{"repo": r["repo"], "language_group": r["group"], "head_sha": r["head"],
                   "commits_scanned": r["commits_scanned"], "candidates": r["candidates"],
                   "selected": {"bug": sum(i["kind"] == "bug" for i in r["instances"]),
                                "clean": sum(i["kind"] == "clean" for i in r["instances"])},
                   "path_exclude_regex": dict((n, e) for g in DEFAULT_REPOS.values()
                                              for n, e in g).get(r["repo"])}
                  for r in results],
        "counts": {"total": len(instances), "by_language": counts,
                   "by_language_group": group_counts},
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest["counts"], indent=2), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
