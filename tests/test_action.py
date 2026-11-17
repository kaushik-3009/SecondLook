"""GitHub Action mode end to end: event file + runner checkout -> pipeline (scripted model,
real test execution) -> stateless posting via fingerprint markers."""
import json

import pytest

from secondlook import action_mode, sandbox
from secondlook.llm import ScriptedLLM
from secondlook.sandbox import Sandbox

from .conftest import git, scripted_responder
from .test_worker_e2e import FakeGitHub


@pytest.fixture
def action_env(tiny_repo, tmp_path, monkeypatch):
    monkeypatch.setitem(sandbox.DEFAULT_SETUP, "python", "true")  # use the host's pytest
    monkeypatch.setenv("SECONDLOOK_ENV_CACHE", str(tmp_path / "envcache"))
    summary, outputs = tmp_path / "summary.md", tmp_path / "outputs.txt"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("INPUT_SEVERITY_THRESHOLD", "low")
    fake = FakeGitHub(tiny_repo["path"], tiny_repo["head"], tiny_repo["base"])

    def run(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        event = tmp_path / "event.json"
        event.write_text(json.dumps({"pull_request": {"number": 7, "title": "Avoid negative slicing", "body": "",
                                                       "draft": False, "head": {"sha": fake.head},
                                                       "base": {"sha": fake.base}}}))
        return action_mode.run(event_path=str(event), workspace=str(tiny_repo["path"]), gh=fake,
                               llm=ScriptedLLM(scripted_responder), sandbox=Sandbox("none", timeout=120))

    return fake, tiny_repo, run, summary, outputs


def test_action_posts_confirmed_bug_once_and_resolves_after_fix(action_env):
    fake, repo, run, summary, outputs = action_env
    assert run() == 0
    assert len(fake.reviews) == 1
    [c] = fake.reviews[0]["comments"]
    assert c["path"] == "mylib/seq.py" and "```suggestion" in c["body"] and "Confirmed by execution" in c["body"]
    assert "confirmed by a failing test" in summary.read_text()
    assert "findings=1" in outputs.read_text() and "confirmed=1" in outputs.read_text()

    # Re-run on the same commit (e.g. a re-triggered workflow): nothing new is posted.
    assert run() == 0
    assert len(fake.reviews) == 1 and len(fake.comments) == 1

    # Author fixes the flagged line: the bug is refuted, the thread is resolved.
    p = repo["path"]
    (p / "mylib" / "seq.py").write_text((p / "mylib" / "seq.py").read_text().replace("len(items) - n + 1", "len(items) - n"))
    git(p, "commit", "-qam", "fix")
    fake.head = git(p, "rev-parse", "HEAD").strip()
    for cm in fake.comments:  # GitHub reports where each comment was originally made
        cm.update(original_commit_id=repo["head"], original_line=cm["line"])
    assert run() == 0
    assert fake.resolved == [f"T{fake.comments[0]['id']}"] and len(fake.reviews) == 1


def test_action_fail_on_confirmed(action_env):
    fake, repo, run, summary, outputs = action_env
    assert run(INPUT_FAIL_ON="confirmed") == 1


def test_action_ignores_non_pr_events(tmp_path):
    ev = tmp_path / "e.json"
    ev.write_text(json.dumps({"push": {}}))
    assert action_mode.run(event_path=str(ev), workspace=str(tmp_path)) == 0
