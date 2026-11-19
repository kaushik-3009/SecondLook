import os
import subprocess

import pytest

# Tests use a dedicated database; never the one in DATABASE_URL.
TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/secondlook_test")
os.environ["DATABASE_URL"] = TEST_DB
os.environ.setdefault("GITHUB_WEBHOOK_SECRET", "test-secret")
os.environ.setdefault("SECONDLOOK_CHECK_RUNS", "1")


def _db_available() -> bool:
    try:
        import psycopg

        admin = TEST_DB.rsplit("/", 1)[0] + "/postgres"
        with psycopg.connect(admin, autocommit=True, connect_timeout=3) as c:
            name = TEST_DB.rsplit("/", 1)[1]
            if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone():
                c.execute(f'CREATE DATABASE "{name}"')
        return True
    except Exception:
        return False


DB_OK = _db_available()


@pytest.fixture
def database():
    if not DB_OK:
        pytest.skip("postgres not available")
    from secondlook import db

    db.migrate()
    with db.tx() as c:
        c.execute("""TRUNCATE webhook_deliveries, jobs, reviews, findings, comments, feedback, llm_calls,
                     gh_rate_buckets, installations, accounts, stripe_events, app_credentials, setup_states RESTART IDENTITY CASCADE""")
    yield db


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout


@pytest.fixture
def tiny_repo(tmp_path):
    """A Python repo whose PR introduces an off-by-one bug in `last_n`."""
    repo = tmp_path / "repo"
    (repo / "mylib").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "mylib" / "__init__.py").write_text("")
    (repo / "mylib" / "seq.py").write_text(
        "def last_n(items, n):\n"
        "    \"\"\"Return the last n items of a list.\"\"\"\n"
        "    if n <= 0:\n"
        "        return []\n"
        "    return items[-n:]\n"
        "\n"
        "\n"
        "def total(items):\n"
        "    return sum(items)\n"
    )
    (repo / "tests" / "test_seq.py").write_text(
        "from mylib.seq import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n")
    (repo / "conftest.py").write_text("")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    base = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "feature")
    (repo / "mylib" / "seq.py").write_text(
        "def last_n(items, n):\n"
        "    \"\"\"Return the last n items of a list.\"\"\"\n"
        "    if n <= 0:\n"
        "        return []\n"
        "    start = len(items) - n + 1\n"
        "    return items[max(start, 0):]\n"
        "\n"
        "\n"
        "def total(items):\n"
        "    return sum(items)\n"
    )
    git(repo, "commit", "-qam", "Avoid negative slicing in last_n")
    head = git(repo, "rev-parse", "HEAD").strip()
    return {"path": repo, "base": base, "head": head}


def scripted_responder(stage: str, user: str) -> dict:
    """Deterministic stand-in for the model, specialised to `tiny_repo`."""
    if stage == "candidates":
        return {"candidates": [
            {"path": "mylib/seq.py", "line": 5, "end_line": 6, "severity": "high", "category": "off-by-one",
             "title": "last_n returns n-1 items", "explanation": "`start` is off by one.",
             "failing_scenario": "last_n([1,2,3], 2) returns [3] instead of [2, 3]", "confidence": 0.9,
             "suggested_fix": {"start_line": 5, "end_line": 5, "replacement": "    start = len(items) - n"},
             "rule_id": ""},
            {"path": "mylib/seq.py", "line": 9, "end_line": 9, "severity": "medium", "category": "type-error",
             "title": "total crashes on empty input", "explanation": "sum of empty list fails",
             "failing_scenario": "total([]) raises", "confidence": 0.6,
             "suggested_fix": {"start_line": 0, "end_line": 0, "replacement": ""}, "rule_id": ""},
            {"path": "mylib/seq.py", "line": 1, "end_line": 1, "severity": "low", "category": "other",
             "title": "Consider renaming last_n for readability", "explanation": "naming",
             "failing_scenario": "n/a", "confidence": 0.3,
             "suggested_fix": {"start_line": 0, "end_line": 0, "replacement": ""}, "rule_id": ""},
        ]}
    if stage == "write_test":
        if "last_n returns n-1 items" in user:
            return {"testable": True, "reason": "", "test_path": "tests/test_secondlook_last_n.py",
                    "test_code": "from mylib.seq import last_n\n\n\ndef test_last_two():\n    assert last_n([1, 2, 3], 2) == [2, 3]\n",
                    "command": "python -m pytest -x -q -p no:cacheprovider tests/test_secondlook_last_n.py",
                    "bug_manifestation": "assert [3] == [2, 3]"}
        return {"testable": True, "reason": "", "test_path": "tests/test_secondlook_total.py",
                "test_code": "from mylib.seq import total\n\n\ndef test_empty():\n    assert total([]) == 0\n",
                "command": "python -m pytest -x -q -p no:cacheprovider tests/test_secondlook_total.py",
                "bug_manifestation": "exception"}
    if stage == "judge":
        return {"verdict": "confirmed", "introduced_by_pr": "yes", "explanation": "fails on head, passes on base"}
    if stage == "skeptic":
        return {"upheld": False, "confidence": 0.2, "explanation": "not a bug"}
    raise AssertionError(stage)
