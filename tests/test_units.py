import hashlib
import hmac

from secondlook import diff as diffmod
from secondlook import repo_config as rc
from secondlook.context import brace_functions, enclosing_functions, python_functions
from secondlook.github.ratelimit import MemoryTokenBucket
from secondlook.llm import cost_usd
from secondlook.pipeline import filter as stage3
from secondlook.pipeline.types import Candidate, Fix
from secondlook.pipeline.verify import classify
from secondlook.poster import format_comment
from secondlook.sandbox import RunResult
from secondlook.webhooks import verify_signature

DIFF = """diff --git a/pkg/a.py b/pkg/a.py
index 1..2 100644
--- a/pkg/a.py
+++ b/pkg/a.py
@@ -1,5 +1,6 @@
 def f(x):
-    return x + 1
+    y = x + 2
+    return y

 def g():
     pass
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1 @@
-old
+new
"""


def test_diff_parse_lines():
    files = diffmod.parse(DIFF)
    assert [f.path for f in files] == ["pkg/a.py", "README.md"]
    a = files[0]
    assert a.added_lines == {2, 3}
    assert a.commentable_lines == {1, 2, 3, 4, 5, 6}
    assert a.removed_old_lines == {2}
    assert "    2 +     y = x + 2" in a.annotated()
    assert diffmod.nearest_commentable(a, 10) is None
    assert diffmod.nearest_commentable(a, 7) == 6


def test_diff_new_and_deleted_files():
    d = ("diff --git a/n.py b/n.py\nnew file mode 100644\n--- /dev/null\n+++ b/n.py\n@@ -0,0 +1,2 @@\n+a\n+b\n"
         "diff --git a/o.py b/o.py\ndeleted file mode 100644\n--- a/o.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n")
    n, o = diffmod.parse(d)
    assert n.old_path is None and n.added_lines == {1, 2}
    assert o.deleted


def test_repo_config_parse_and_globs():
    cfg = rc.parse("""
severity_threshold: high
max_comments: 2
ignore_paths: ["generated/**", "*.pb.go"]
rules:
  - id: no-print
    description: Library code must not print
    severity: low
    paths: ["src/**"]
sandbox:
  timeout: 60
bogus: 1
""")
    assert cfg.severity_threshold == "high" and cfg.max_comments == 2
    assert cfg.ignored("generated/x/y.py") and cfg.ignored("a.pb.go") and cfg.ignored("docs/intro.md")
    assert not cfg.ignored("src/app.py")
    assert [r.id for r in cfg.rules_for("src/a/b.py")] == ["no-print"]
    assert cfg.rules_for("lib/a.py") == []
    assert cfg.sandbox.timeout == 60
    assert any("bogus" in e for e in cfg.errors)
    assert not cfg.passes_severity("medium") and cfg.passes_severity("critical")
    bad = rc.parse("severity_threshold: urgent\n: [")
    assert bad.errors


def test_glob_semantics():
    assert rc.glob_match("**/*.md", "README.md")
    assert rc.glob_match("**/*.md", "a/b/c.md")
    assert rc.glob_match("docs/", "docs/a/b.txt")
    assert not rc.glob_match("src/*.py", "src/a/b.py")


def test_function_extraction():
    src = "import x\n\n@dec\ndef a():\n    return 1\n\nclass K:\n    def m(self):\n        pass\n"
    names = {n for n, *_ in python_functions(src)}
    assert {"a", "K", "m"} <= names
    assert enclosing_functions(src, "python", {9})[0][0] == "m"
    go = "package x\n\nfunc (s *S) Foo(a int) error {\n\tif a > 0 {\n\t\treturn nil\n\t}\n\treturn nil\n}\n"
    assert brace_functions(go, "go") == [("Foo", 3, 8)]
    js = "export async function load(x) {\n  const y = `}`;\n  return y;\n}\nconst h = (a) => {\n  return a;\n};\n"
    got = brace_functions(js, "javascript")
    assert ("load", 1, 4) in got and ("h", 5, 7) in got


def test_signature():
    body = b'{"a":1}'
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert verify_signature("s3cret", body, sig)
    assert not verify_signature("s3cret", body + b" ", sig)
    assert not verify_signature("s3cret", body, None)
    assert not verify_signature(None, body, sig)


def test_memory_bucket_refills():
    now = [0.0]
    slept = []
    b = MemoryTokenBucket(3, 1.0, clock=lambda: now[0], sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    for _ in range(3):
        assert b.try_acquire(1) == 0
    assert b.try_acquire(1) > 0
    b.acquire(1)
    assert slept and abs(sum(slept) - 1.0) < 1e-6
    assert b.try_acquire(2) == 0  # other installation has its own bucket


def test_classify_outcomes():
    assert classify("python", RunResult(0, "1 passed", 1)) == "pass"
    assert classify("python", RunResult(1, "1 failed", 1)) == "fail"
    assert classify("python", RunResult(2, "ERROR collecting", 1)) == "infra"
    assert classify("python", RunResult(1, "ModuleNotFoundError: No module named 'x'", 1)) == "infra"
    assert classify("go", RunResult(1, "--- FAIL: TestX\nFAIL", 1)) == "fail"
    assert classify("go", RunResult(1, "./a_test.go:3: undefined: Foo\nFAIL x [build failed]", 1)) == "infra"
    assert classify("go", RunResult(0, "testing: warning: no tests to run\nok", 1)) == "infra"
    assert classify("go", RunResult(1, "go: github.com/x/y@v0.3.1: module lookup disabled by GOPROXY=off", 1)) == "infra"
    assert classify("javascript", RunResult(1, "AssertionError: expected 1 to equal 2", 1)) == "fail"
    assert classify("javascript", RunResult(1, "Error: Cannot find module './x'", 1)) == "infra"
    assert classify("python", RunResult(124, "", 1, timed_out=True)) == "infra"


def _cand(**kw):
    base = dict(path="pkg/a.py", line=2, end_line=2, severity="high", category="logic", title="Adds 2 instead of 1",
                explanation="wrong increment", failing_scenario="f(1) == 3", confidence=0.9)
    base.update(kw)
    return Candidate(**base)


def test_filter_gates_and_ranking():
    files = diffmod.parse(DIFF)
    cfg = rc.RepoConfig(max_comments=2, min_tier="plausible", severity_threshold="medium")
    cands = [
        _cand(tier="confirmed"),
        _cand(line=3, title="Same thing again, y is wrong", tier="plausible"),  # dup (nearby line)
        _cand(line=50, tier="confirmed"),                                      # outside diff
        _cand(path="README.md", tier="confirmed"),                             # ignored path
        _cand(line=3, tier="refuted"),
        _cand(line=6, severity="low", category="other", title="Consider renaming g", tier="plausible"),
        _cand(line=1, severity="low", title="Off by one in f signature", tier="plausible"),  # below severity
        _cand(line=6, title="g is a no-op", tier="unverified"),                  # below tier
    ]
    kept = stage3.select(cands, files, cfg, None)
    assert [c.line for c in kept] == [2]
    reasons = [c.dropped_reason for c in cands]
    assert reasons == [None, "duplicate", "outside_diff", "ignored_path", "refuted", "style", "below_severity", "below_tier"]


def test_filter_no_verify_uses_confidence():
    files = diffmod.parse(DIFF)
    cfg = rc.RepoConfig(severity_threshold="low")
    lo, hi = _cand(confidence=0.3), _cand(line=6, confidence=0.8, title="g ignores input")
    kept = stage3.select([lo, hi], files, cfg, None, verification_enabled=False)
    assert kept == [hi] and hi.tier == "plausible" and lo.dropped_reason == "below_tier"


def test_suggestion_anchoring_and_format():
    files = diffmod.parse(DIFF)
    cfg = rc.RepoConfig(severity_threshold="low")
    c = _cand(tier="confirmed", fix=Fix(2, 3, "    return x + 1"))
    c.verification = {"test": {"test_path": "t.py", "command": "pytest t.py", "test_code": "assert f(1) == 2"},
                      "attempts": [{"head": {"output": "E assert 3 == 2"}, "base_class": "pass"}]}
    stage3.select([c], files, cfg, None)
    assert (c.comment_start_line, c.comment_line) == (2, 3)
    body = format_comment(c)
    assert "```suggestion\n    return x + 1\n```" in body
    assert "Confirmed by execution" in body and "passes** on the base branch" in body
    assert f"secondlook:fp={c.fingerprint}" in body
    # A fix outside commentable lines is shown as a plain code block instead.
    d = _cand(tier="confirmed", fix=Fix(40, 41, "x"))
    stage3.select([d], files, cfg, None)
    assert "```suggestion" not in format_comment(d) and "Suggested fix" in format_comment(d)


def test_fingerprint_stable_across_line_moves():
    a, b = _cand(line=2), _cand(line=40)
    assert a.compute_fingerprint("    y = x + 2") == b.compute_fingerprint("  y   =  x + 2 ")
    assert a.compute_fingerprint("y = 1") != b.compute_fingerprint("y = 2")


def test_cost():
    assert abs(cost_usd("claude-opus-5-5", 1_000_000, 100_000) - 6.0) < 1e-9
    assert cost_usd("claude-sonnet-5-5", 0, 0, cache_read=1_000_000) == 0.10


def test_candidate_from_llm_normalises():
    c = Candidate.from_llm({"path": "./b/x.py", "line": 3, "end_line": 0, "confidence": 85,
                            "suggested_fix": {"start_line": 3, "end_line": 0, "replacement": "z"}})
    assert c.path == "x.py" and c.end_line == 3 and c.confidence == 0.85 and c.fix.end_line == 3


def test_classify_js_loader_errors_and_silence():
    assert classify("javascript", RunResult(1, "", 1)) == "infra"
    assert classify("javascript", RunResult(1, "Error [ERR_REQUIRE_ESM]: require() of ES Module", 1)) == "infra"
    assert classify("javascript", RunResult(1, "  code: 'MODULE_NOT_FOUND',", 1)) == "infra"
    assert classify("javascript", RunResult(1, "TypeError: chalk.hasColor is not a function\n  1 failing", 1)) == "fail"


def test_classify_npx_offline_download_is_infra():
    out = "npm error code EAI_AGAIN\nnpm error request to https://registry.npmjs.org/jest failed"
    assert classify("javascript", RunResult(1, out, 1)) == "infra"


def test_java_support():
    from secondlook.context import brace_functions

    src = ("package a;\n\npublic class Seq {\n"
           "    public static <T> List<T> lastN(List<T> items, int n) throws IOException {\n"
           "        if (n <= 0) {\n            return List.of();\n        }\n"
           "        return items.subList(items.size() - n + 1, items.size());\n    }\n\n"
           "    @Override\n    public String toString() {\n        return \"Seq\";\n    }\n}\n")
    names = {(n, s, e) for n, s, e in brace_functions(src, "java")}
    assert ("lastN", 4, 9) in names and ("toString", 12, 14) in names
    assert classify("java", RunResult(1, "[ERROR] COMPILATION ERROR :\n cannot find symbol", 1)) == "infra"
    assert classify("java", RunResult(1, "Tests run: 1, Failures: 1\n[ERROR] There are test failures.\nBUILD FAILURE\n"
                                         "[ERROR] Failed to execute goal surefire", 1)) == "fail"
    assert classify("java", RunResult(1, "BUILD FAILURE\n[ERROR] Failed to execute goal ... Could not resolve dependencies", 1)) == "infra"


def test_setup_scripts_are_valid_shell():
    import subprocess

    from secondlook.sandbox import DEFAULT_SETUP, ENV_PREFIX

    for lang, script in {**DEFAULT_SETUP, **{f"prefix-{k}": v for k, v in ENV_PREFIX.items()}}.items():
        p = subprocess.run(["sh", "-n", "-c", script], capture_output=True, text=True)
        assert p.returncode == 0, f"{lang}: {p.stderr}"
