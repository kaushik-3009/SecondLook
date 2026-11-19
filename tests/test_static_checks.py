"""Model-free check: a pull request that leaves a Python file unparseable."""
import subprocess

from secondlook import checkout
from secondlook import diff as diffmod
from secondlook import repo_config as rc
from secondlook.llm import ScriptedLLM
from secondlook.pipeline import static_checks
from secondlook.pipeline.review import run_review
from secondlook.pipeline.types import ReviewInputs, ReviewOptions
from secondlook.poster import format_comment

GOOD = '''import asyncio


async def check_rate_limit(request):
    key = f"rate_limit:{request.client.host}"
    return key


async def reclaim_tickets():
    while True:
        await asyncio.sleep(1)
'''

# The shape seen in a real project: function bodies replaced by "rest unchanged" comments.
BROKEN = '''import asyncio


async def check_rate_limit(request):
# ... (rest of check_rate_limit)

# Workers
# ... (process_orders, persist_order_to_db remain same)

async def reclaim_tickets():
    while True:
        await asyncio.sleep(1)
'''


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def _repo(tmp_path, files_base: dict, files_head: dict):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    for name, text in files_base.items():
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    for name, text in files_head.items():
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "head")
    head = _git(repo, "rev-parse", "HEAD").strip()
    diff = _git(repo, "diff", f"{base}...{head}")
    hd = checkout.worktree(str(repo), head, str(tmp_path / "w" / "head"))
    bd = checkout.worktree(str(repo), base, str(tmp_path / "w" / "base"))
    return diff, hd, bd


def test_flags_file_broken_by_the_pr(tmp_path):
    diff, hd, bd = _repo(tmp_path, {"main.py": GOOD}, {"main.py": BROKEN})
    found = static_checks.syntax_regressions(diffmod.parse(diff), hd, bd)
    assert len(found) == 1
    c = found[0]
    assert c.path == "main.py" and c.tier == "confirmed" and c.severity == "critical"
    assert "IndentationError" in c.verification["static"]["error"]
    assert c.line in diffmod.parse(diff)[0].commentable_lines


def test_ignores_file_that_never_parsed(tmp_path):
    py2 = 'print "hello"\n'
    diff, hd, bd = _repo(tmp_path, {"old.py": py2}, {"old.py": py2 + 'print "again"\n'})
    assert static_checks.syntax_regressions(diffmod.parse(diff), hd, bd) == []


def test_flags_new_broken_file_and_skips_other_languages(tmp_path):
    diff, hd, bd = _repo(tmp_path, {"keep.txt": "x\n"},
                         {"new.py": "def f(:\n    pass\n", "app.js": "function (\n", "keep.txt": "y\n"})
    found = static_checks.syntax_regressions(diffmod.parse(diff), hd, bd)
    assert [c.path for c in found] == ["new.py"]


def test_valid_change_is_silent(tmp_path):
    diff, hd, bd = _repo(tmp_path, {"main.py": GOOD}, {"main.py": GOOD + "\n\nX = 1\n"})
    assert static_checks.syntax_regressions(diffmod.parse(diff), hd, bd) == []


def test_review_posts_it_even_when_the_model_finds_nothing(tmp_path):
    diff, hd, bd = _repo(tmp_path, {"main.py": GOOD}, {"main.py": BROKEN})
    llm = ScriptedLLM(lambda stage, user: {"findings": []})
    cfg = rc.RepoConfig(min_tier="confirmed")
    res = run_review(ReviewInputs(repo="o/r", title="t", body="", diff=diff, head_dir=hd, base_dir=bd),
                     cfg, llm, None, ReviewOptions(verify=False))
    assert [c.category for c in res.posted] == ["syntax-error"]
    body = format_comment(res.posted[0])
    assert "Confirmed without a model" in body and "IndentationError" in body

    off = run_review(ReviewInputs(repo="o/r", title="t", body="", diff=diff, head_dir=hd, base_dir=bd),
                     cfg, llm, None, ReviewOptions(verify=False, static_checks=False))
    assert off.posted == []


def test_python_candidates_are_not_executed_when_a_changed_file_does_not_parse(tmp_path):
    diff, hd, bd = _repo(tmp_path, {"main.py": GOOD}, {"main.py": BROKEN})
    calls = []

    def responder(stage, user):
        calls.append(stage)
        if stage == "candidates":
            return {"candidates": [{"path": "main.py", "line": 10, "severity": "high", "category": "logic",
                                  "title": "Reaper never stops", "explanation": "x", "failing_scenario": "y",
                                  "confidence": 0.9}]}
        raise AssertionError(f"no test should be written, got stage {stage}")

    from secondlook.sandbox import Sandbox
    res = run_review(ReviewInputs(repo="o/r", title="t", body="", diff=diff, head_dir=hd, base_dir=bd),
                     rc.RepoConfig(), ScriptedLLM(responder), Sandbox("none"), ReviewOptions())
    assert calls == ["candidates"]
    model_cand = next(c for c in res.candidates if c.category == "logic")
    assert model_cand.verification["outcome"] == "not_executed"
    assert "does not parse" in model_cand.verification["not_executed_reason"]


def test_new_undefined_name_is_reported_on_the_changed_line(tmp_path):
    base = "from functools import partial\n\n\ndef get_in(keys, d):\n    return d\n"
    head = "from functools import partial\n\n\ndef get_in(keys, d):\n    return reduce(lambda a, k: a[k], keys, d)\n"
    diff, hd, bd = _repo(tmp_path, {"t.py": base}, {"t.py": head})
    found = static_checks.undefined_names(diffmod.parse(diff), hd, bd)
    assert [(c.title, c.line, c.tier) for c in found] == [("`reduce` is not defined", 5, "confirmed")]
    assert "NameError" in found[0].verification["static"]["error"]


def test_undefined_name_already_in_base_or_dynamic_namespace_is_ignored(tmp_path):
    base = "def f():\n    return missing\n"
    diff, hd, bd = _repo(tmp_path, {"a.py": base, "b.py": "x = 1\n"},
                         {"a.py": base + "\n\ndef g():\n    return missing\n",
                          "b.py": "from os.path import *\nx = join('a', 'b')\n"})
    assert static_checks.undefined_names(diffmod.parse(diff), hd, bd) == []


def test_go_file_broken_by_the_pr(tmp_path):
    import shutil
    import pytest
    if not shutil.which("gofmt"):
        pytest.skip("gofmt not installed")
    good = "package m\n\nfunc F() int {\n\treturn 1\n}\n"
    bad = "package m\n\nfunc F() int {\n\treturn 1\n\n// ... rest unchanged\n"
    diff, hd, bd = _repo(tmp_path, {"m.go": good, "ok.go": "package m\n"}, {"m.go": bad, "ok.go": "package m\n\nvar X = 1\n"})
    found = static_checks.parse_regressions_go_js(diffmod.parse(diff), hd, bd)
    assert [c.path for c in found] == ["m.go"] and found[0].verification["static"]["check"] == "go-parse"


def test_js_file_broken_by_the_pr_but_not_new_or_already_broken_files(tmp_path):
    import shutil
    import pytest
    if not shutil.which("node"):
        pytest.skip("node not installed")
    diff, hd, bd = _repo(tmp_path,
                         {"a.js": "function f() {\n  return 1;\n}\nmodule.exports = f;\n", "old.js": "const x = <div/>;\n"},
                         {"a.js": "function f() {\n  return 1;\n\nmodule.exports = f;\n", "old.js": "const x = <div/>;\nconst y = 2;\n",
                          "new.js": "export default <App/>;\n"})
    found = static_checks.parse_regressions_go_js(diffmod.parse(diff), hd, bd)
    assert [c.path for c in found] == ["a.js"]
    assert "SyntaxError" in found[0].verification["static"]["error"]


def test_context_shows_each_changed_function_before_the_pr(tmp_path):
    from secondlook import context as ctxmod
    base = "def keep():\n    return 0\n\n\ndef f(x):\n    return x + 1\n"
    head = "def keep():\n    return 0\n\n\ndef f(x):\n    return x + 2\n\n\ndef new_one():\n    return 5\n"
    diff, hd, bd = _repo(tmp_path, {"m.py": base}, {"m.py": head})
    ctx = ctxmod.build(hd, "o/r", "t", "", diff, rc.RepoConfig(), base_dir=bd)
    by = {f.name: f for f in ctx.functions}
    assert by["f"].before == "def f(x):\n    return x + 1" and by["f"].before_start == 5
    assert by["new_one"].before == ""
    text = ctx.render()
    assert "Before this pull request" in text and "(New in this pull request.)" in text
    assert "    5  def f(x):\n    6      return x + 1" in text
