"""What counts as evidence: coverage-gated refutation, fix checks, second tests, probes.

Real test execution (local backend), scripted model."""
import subprocess

from secondlook import checkout
from secondlook import repo_config as rc
from secondlook.llm import ScriptedLLM
from secondlook.pipeline.review import run_review
from secondlook.pipeline.types import ReviewInputs, ReviewOptions
from secondlook.poster import format_comment
from secondlook.sandbox import Sandbox

from .conftest import scripted_responder


def _inputs(tiny_repo, tmp_path):
    repo = str(tiny_repo["path"])
    diff = subprocess.run(["git", "-C", repo, "diff", f"{tiny_repo['base']}...{tiny_repo['head']}"],
                          capture_output=True, text=True, check=True).stdout
    head = checkout.worktree(repo, tiny_repo["head"], str(tmp_path / "w" / "head"))
    base = checkout.worktree(repo, tiny_repo["base"], str(tmp_path / "w" / "base"))
    return ReviewInputs(repo="o/r", title="Avoid negative slicing", body="", diff=diff, head_dir=head, base_dir=base)


def _cfg(**kw):
    cfg = rc.RepoConfig(severity_threshold="low", **kw)
    cfg.sandbox.setup = "true"  # the host's pytest
    return cfg


def _review(tiny_repo, tmp_path, responder, **kw):
    return run_review(_inputs(tiny_repo, tmp_path), _cfg(**kw), ScriptedLLM(responder), Sandbox("none", timeout=120),
                      ReviewOptions(parallelism=1))


def _by_title(res):
    return {c.title: c for c in res.candidates}


def test_confirmed_bug_gets_its_fix_checked(tiny_repo, tmp_path):
    res = _review(tiny_repo, tmp_path, scripted_responder)
    real = _by_title(res)["last_n returns n-1 items"]
    assert real.tier == "confirmed"
    assert real.verification["attempts"][-1]["reached"] is True
    assert real.verification["fix_check"] == "passed" and real.fix is not None
    assert "Fix checked" in format_comment(real)
    # The other suspicion's test called total(), so its pass is real evidence.
    false = _by_title(res)["total crashes on empty input"]
    assert false.tier == "refuted" and false.verification["attempts"][-1]["reached"] is True


def test_wrong_fix_is_withheld(tiny_repo, tmp_path):
    def responder(stage, user):
        out = scripted_responder(stage, user)
        if stage == "candidates":
            out["candidates"][0]["suggested_fix"]["replacement"] = "    start = len(items) - n + 2"
        return out

    real = _by_title(_review(tiny_repo, tmp_path, responder))["last_n returns n-1 items"]
    assert real.tier == "confirmed"
    assert real.verification["fix_check"] == "failed" and real.fix is None
    assert "Fix checked" not in format_comment(real)


def test_passing_test_that_never_ran_the_code_does_not_refute(tiny_repo, tmp_path):
    calls = []

    def responder(stage, user):
        if stage == "write_test" and "total crashes" in user:
            calls.append(user)
            return {"testable": True, "reason": "", "test_path": "tests/test_secondlook_total.py",
                    "test_code": "from mylib.seq import last_n\n\n\ndef test_unrelated():\n    assert last_n([1], 0) == []\n",
                    "command": "python -m pytest -x -q -p no:cacheprovider tests/test_secondlook_total.py",
                    "bug_manifestation": "exception"}
        return scripted_responder(stage, user)

    false = _by_title(_review(tiny_repo, tmp_path, responder))["total crashes on empty input"]
    assert false.verification["outcome"] == "inconclusive"
    assert false.tier != "refuted" and false.dropped_reason != "refuted"
    assert false.verification["uncovered_passes"] == 3
    assert all(a["reached"] is False and a["head_class"] == "pass" for a in false.verification["attempts"])
    assert "never executed lines 9-9" in calls[-1]  # the retry was told why


def test_double_check_requires_a_second_passing_test(tiny_repo, tmp_path):
    seen = []

    def responder(stage, user):
        if stage == "write_test" and "total crashes" in user:
            seen.append(user)
        return scripted_responder(stage, user)

    false = _by_title(_review(tiny_repo, tmp_path, responder, double_check_refutations=True))["total crashes on empty input"]
    assert false.tier == "refuted" and false.verification["double_checked"] is True
    assert len(seen) == 2 and "another angle" in seen[1]


def test_explore_runs_a_probe_and_shows_its_output_to_the_test_writer(tiny_repo, tmp_path):
    prompts = []

    def responder(stage, user):
        if stage == "explore":
            return {"script_path": "probe_sl.py", "command": "python probe_sl.py",
                    "script": "from mylib.seq import last_n\nprint('PROBE', last_n([1, 2, 3], 2))\n"}
        if stage == "write_test":
            prompts.append(user)
        return scripted_responder(stage, user)

    res = _review(tiny_repo, tmp_path, responder, explore=True)
    real = _by_title(res)["last_n returns n-1 items"]
    assert "PROBE [3]" in real.verification["explore"]["output"]
    assert any("PROBE [3]" in p for p in prompts)
    assert real.tier == "confirmed"


def _repo_with_existing_test(tmp_path, base_test: str):
    from .conftest import git
    repo = tmp_path / "r2"
    (repo / "mylib").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "mylib" / "__init__.py").write_text("")
    (repo / "conftest.py").write_text("")
    (repo / "mylib" / "seq.py").write_text("def last_n(items, n):\n    if n <= 0:\n        return []\n    return items[-n:]\n")
    (repo / "tests" / "test_seq.py").write_text(base_test)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    base = git(repo, "rev-parse", "HEAD").strip()
    (repo / "mylib" / "seq.py").write_text(
        "def last_n(items, n):\n    if n <= 0:\n        return []\n    start = len(items) - n + 1\n    return items[max(start, 0):]\n")
    git(repo, "commit", "-qam", "change")
    head = git(repo, "rev-parse", "HEAD").strip()
    return {"path": repo, "base": base, "head": head}


def test_existing_test_that_breaks_is_reported_without_a_model(tmp_path):
    r = _repo_with_existing_test(tmp_path, "from mylib.seq import last_n\n\n\ndef test_two():\n    assert last_n([1, 2, 3], 2) == [2, 3]\n\n\n"
                                           "def test_zero():\n    assert last_n([1], 0) == []\n")
    res = run_review(_inputs(r, tmp_path), _cfg(min_tier="confirmed"), ScriptedLLM(lambda s, u: {"candidates": []}),
                     Sandbox("none", timeout=120), ReviewOptions())
    assert [c.category for c in res.posted] == ["regression"]
    c = res.posted[0]
    assert c.verification["existing_tests"]["failed"] == ["tests/test_seq.py::test_two"]
    assert c.path == "mylib/seq.py" and c.line == 4
    body = format_comment(c)
    assert "Confirmed by your own tests" in body and "test_two" in body


def test_test_already_failing_on_base_is_not_reported(tmp_path):
    r = _repo_with_existing_test(tmp_path, "def test_broken():\n    assert 1 == 2\n\n\nfrom mylib.seq import last_n\n")
    res = run_review(_inputs(r, tmp_path), _cfg(), ScriptedLLM(lambda s, u: {"candidates": []}),
                     Sandbox("none", timeout=120), ReviewOptions())
    assert res.posted == []


def test_existing_tests_can_be_turned_off(tmp_path):
    r = _repo_with_existing_test(tmp_path, "from mylib.seq import last_n\n\n\ndef test_two():\n    assert last_n([1, 2, 3], 2) == [2, 3]\n")
    res = run_review(_inputs(r, tmp_path), _cfg(existing_tests=False), ScriptedLLM(lambda s, u: {"candidates": []}),
                     Sandbox("none", timeout=120), ReviewOptions())
    assert res.posted == []
