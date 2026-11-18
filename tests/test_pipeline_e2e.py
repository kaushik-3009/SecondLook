"""End-to-end pipeline on a real git repo with real test execution in the sandbox.
The LLM is scripted (tests/conftest.py), everything else is real."""
import os
import subprocess

import pytest

from secondlook import checkout
from secondlook import repo_config as rc
from secondlook.llm import ScriptedLLM
from secondlook.pipeline.review import run_review
from secondlook.pipeline.types import ReviewInputs, ReviewOptions
from secondlook.sandbox import Sandbox

from .conftest import scripted_responder


def _inputs(tiny_repo, tmp_path):
    repo = str(tiny_repo["path"])
    diff = subprocess.run(["git", "-C", repo, "diff", f"{tiny_repo['base']}...{tiny_repo['head']}"],
                          capture_output=True, text=True, check=True).stdout
    head = checkout.worktree(repo, tiny_repo["head"], str(tmp_path / "w" / "head"))
    base = checkout.worktree(repo, tiny_repo["base"], str(tmp_path / "w" / "base"))
    return ReviewInputs(repo="o/r", title="Avoid negative slicing", body="", diff=diff, head_dir=head, base_dir=base)


BACKENDS = ["none"]
if subprocess.run(["unshare", "-rn", "true"], capture_output=True).returncode == 0:
    BACKENDS.append("unshare")
if os.environ.get("SL_DOCKER_TESTS") == "1":
    BACKENDS.append("docker")


@pytest.mark.parametrize("backend", BACKENDS)
def test_pipeline_confirms_real_bug_and_refutes_false_one(tiny_repo, tmp_path, backend):
    cfg = rc.RepoConfig(severity_threshold="low")
    if backend != "docker":
        cfg.sandbox.setup = "true"  # use the host's pytest; docker installs it in the image
    llm = ScriptedLLM(scripted_responder)
    res = run_review(_inputs(tiny_repo, tmp_path), cfg, llm, Sandbox(backend, timeout=120), ReviewOptions(parallelism=2))
    by_title = {c.title: c for c in res.candidates}
    real = by_title["last_n returns n-1 items"]
    assert real.tier == "confirmed", real.verification
    att = real.verification["attempts"][-1]
    assert att["head_class"] == "fail" and att["base_class"] == "pass"
    false = by_title["total crashes on empty input"]
    assert false.tier == "refuted" and false.dropped_reason == "refuted"   # its test passed on HEAD
    style = by_title["Consider renaming last_n for readability"]
    assert style.dropped_reason in ("style", "skeptic_refuted", "refuted")
    assert [c.title for c in res.posted] == ["last_n returns n-1 items"]
    assert real.fix and real.comment_line == 5
    assert res.usage["llm_calls"] >= 4 and res.sandbox_seconds > 0


def test_pipeline_without_verification_posts_by_confidence(tiny_repo, tmp_path):
    cfg = rc.RepoConfig(severity_threshold="low")
    res = run_review(_inputs(tiny_repo, tmp_path), cfg, ScriptedLLM(scripted_responder), None,
                     ReviewOptions(verify=False))
    titles = {c.title for c in res.posted}
    # Without execution the false positive (confidence 0.6) gets through: this is
    # exactly the precision gap the verification stage closes.
    assert "last_n returns n-1 items" in titles and "total crashes on empty input" in titles


def test_sandbox_has_no_network(tmp_path):
    sb = Sandbox("unshare")
    if not sb.available():
        pytest.skip("unshare unavailable")
    (tmp_path / "r").mkdir()
    res = sb.run(str(tmp_path / "r"), "python", "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\"", {})
    assert res.exit_code != 0 and ("unreachable" in res.output.lower() or "error" in res.output.lower())


def test_sandbox_refuses_path_escape(tmp_path):
    (tmp_path / "r").mkdir()
    res = Sandbox("none").run(str(tmp_path / "r"), "python", "true", {"../../evil.py": "x"})
    assert res.error and "outside" in res.error


def test_custom_test_command_is_used(tiny_repo, tmp_path):
    cfg = rc.RepoConfig(severity_threshold="low")
    cfg.sandbox.setup = "true"
    cfg.sandbox.test_command = "python -m pytest -q -p no:cacheprovider {test_file}"
    res = run_review(_inputs(tiny_repo, tmp_path), cfg, ScriptedLLM(scripted_responder), Sandbox("none", timeout=120),
                     ReviewOptions(parallelism=1))
    real = {c.title: c for c in res.candidates}["last_n returns n-1 items"]
    att = real.verification["attempts"][-1]
    assert att["test"]["command"] == f"python -m pytest -q -p no:cacheprovider {att['test']['test_path']}"
    assert real.tier == "confirmed"
