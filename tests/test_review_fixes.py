"""Regression tests for issues found in code review."""
import os
import subprocess
from types import SimpleNamespace

import pytest

from secondlook import checkout
from secondlook import diff as diffmod
from secondlook import repo_config as rc
from secondlook.context import build, safe_read
from secondlook.llm import LLM, Ledger, LLMError
from secondlook.pipeline import filter as stage3
from secondlook.pipeline.types import Candidate

from .conftest import git
from .test_llm import SCHEMA, FakeClient, _msg


def test_symlinks_are_never_read(tmp_path):
    secret = tmp_path / "secret.env"
    secret.write_text("SECRET_KEY=hunter2\n")
    repo = tmp_path / "r"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "ok.py").write_text("x = 1\n")
    os.symlink(secret, repo / "settings.py")
    os.symlink(tmp_path, repo / "linkdir")
    assert safe_read(str(repo), "pkg/ok.py") == "x = 1\n"
    assert safe_read(str(repo), "settings.py") is None
    assert safe_read(str(repo), "linkdir/secret.env") is None
    assert safe_read(str(repo), "../secret.env") is None


def test_symlink_in_diff_is_skipped(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.py").write_text("a = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    os.symlink("/etc/hostname", repo / "settings.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "link")
    d = checkout.git_diff(str(repo), "HEAD~1", "HEAD")
    [fd] = diffmod.parse(d)
    assert fd.path == "settings.py" and fd.is_symlink
    ctx = build(str(repo), "o/r", "t", "", d, rc.RepoConfig())
    assert ctx.files == [] and "settings.py" in ctx.skipped_files
    assert "hostname" not in ctx.render() or "/etc/hostname" not in "".join(f.annotated() for f in ctx.files)


def test_form_feed_and_unicode_separators_keep_line_numbers(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.py").write_text("a = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    (repo / "a.py").write_text('a = 1\nb = "\x0c"\nc = " "\nd = "x\ry"\ne = 5\n', newline="")
    git(repo, "commit", "-qam", "edit")
    [fd] = diffmod.parse(checkout.git_diff(str(repo), "HEAD~1", "HEAD"))
    assert fd.added_lines == {2, 3, 4, 5}


def test_non_ascii_paths(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "café.py").write_text("x = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    (repo / "café.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "edit")
    assert [f.path for f in diffmod.parse(checkout.git_diff(str(repo), "HEAD~1", "HEAD"))] == ["café.py"]
    # GitHub-style quoted header (fallback path) is decoded too.
    quoted = 'diff --git "a/caf\\303\\251.py" "b/caf\\303\\251.py"\n--- "a/caf\\303\\251.py"\n+++ "b/caf\\303\\251.py"\n@@ -1 +1 @@\n-x = 1\n+x = 2\n'
    assert diffmod.parse(quoted)[0].path == "café.py"


@pytest.mark.parametrize("text", [
    "sandbox: {timeout: 5m}", "sandbox: {timeout: }", "rules: true", "sandbox: {image: 3}",
    "rules: [{description: 1}]", "max_comments: true", "skip_authors: [1, 2]",
])
def test_bad_config_values_are_reported_not_fatal(text):
    cfg = rc.parse(text)
    assert cfg.errors and cfg.sandbox.timeout == 180 and cfg.max_comments == 5


def test_rule_paths_string_is_a_glob_not_characters():
    cfg = rc.parse("rules: [{id: r, description: d, paths: 'src/**'}]")
    assert cfg.rules[0].paths == ["src/**"] and cfg.rules_for("src/a/b.py") and not cfg.rules_for("lib.py")


def test_identical_lines_get_distinct_fingerprints(tmp_path):
    src = "func a() error {\n\tif err != nil {\n\t\treturn nil, err\n\t}\n}\nfunc b() error {\n\tx, err := g()\n\t\treturn nil, err\n}\n"
    (tmp_path / "m.go").write_text(src)
    diff = "diff --git a/m.go b/m.go\n--- a/m.go\n+++ b/m.go\n@@ -1,9 +1,9 @@\n" + "".join("+" + l + "\n" for l in src.splitlines())
    files = diffmod.parse(diff)
    mk = lambda line: Candidate("m.go", line, line, "high", "error-handling", {3: "error from g swallowed", 8: "wrong indentation level returns early"}[line], "e", "s", 0.9, tier="confirmed")
    a, b = mk(3), mk(8)
    kept = stage3.select([a, b], files, rc.RepoConfig(severity_threshold="low"), str(tmp_path))
    assert a.fingerprint != b.fingerprint and len(kept) == 2


def test_failed_llm_calls_are_still_billed():
    ledger = Ledger()
    llm = LLM("claude-opus-5-5", client=FakeClient(_msg({"x": 1}, stop="max_tokens")))
    with pytest.raises(LLMError):
        llm.json_call(stage="s", system="S", user="U", schema=SCHEMA, ledger=ledger)
    assert len(ledger.calls) == 1 and ledger.cost > 0


def test_docker_daemon_down_is_infra_not_a_failing_test(monkeypatch):
    import subprocess as sp

    from secondlook.pipeline.verify import classify
    from secondlook.sandbox import Sandbox

    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="Cannot connect to the Docker daemon at unix:///var/run/docker.sock.")

    monkeypatch.setattr(sp, "run", fake_run)
    res = Sandbox("docker")._docker("/tmp", "python:3.12-slim", "pytest", network=False, timeout=5)
    assert res.error and classify("python", res) == "infra"
