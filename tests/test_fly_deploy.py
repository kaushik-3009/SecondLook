"""deploy/fly-deploy.sh against a fake flyctl: the right commands, in order, and a setup link at the end."""
import os
import re
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FAKE_FLY = """#!/usr/bin/env bash
echo "$*" >> "$FLY_LOG"
case "$1 $2" in
  "auth whoami") echo "dev@example.com" ;;
  "apps list") echo "NAME OWNER"; [ -n "$EXISTING_APP" ] && echo "$EXISTING_APP personal" ;;
  "volumes list") : ;;
esac
exit 0
"""


def _run(tmp_path, *args, env=None):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    fly = bindir / "fly"
    fly.write_text(FAKE_FLY)
    fly.chmod(fly.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "fly.log"
    e = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FLY_LOG": str(log), "OPENROUTER_API_KEY": "sk-or-test",
         "EXISTING_APP": "", "DATABASE_URL": "", **(env or {})}
    p = subprocess.run(["bash", str(ROOT / "deploy" / "fly-deploy.sh"), *args], capture_output=True, text=True, env=e,
                       timeout=60)
    return p, (log.read_text().splitlines() if log.exists() else [])


def test_fresh_deploy_runs_every_step_and_prints_the_setup_link(tmp_path):
    p, calls = _run(tmp_path, "acme-sl")
    assert p.returncode == 0, p.stderr
    verbs = [" ".join(c.split()[:2]) for c in calls]
    for step in ("apps create", "postgres create", "postgres attach", "volumes create", "secrets set", "deploy --app", "scale count"):
        assert any(v.startswith(step.split()[0]) and step.split()[1] in c for v, c in zip(verbs, calls)), step
    order = [next(i for i, c in enumerate(calls) if c.startswith(s)) for s in
             ("apps create", "postgres create", "volumes create", "secrets set", "deploy", "scale count")]
    assert order == sorted(order)
    secrets = next(c for c in calls if c.startswith("secrets set"))
    assert "OPENROUTER_API_KEY=sk-or-test" in secrets and "PUBLIC_URL=https://acme-sl.fly.dev" in secrets
    token = re.search(r"DASHBOARD_TOKEN=([0-9a-f]{32})", secrets).group(1)
    assert f"https://acme-sl.fly.dev/setup?token={token}" in p.stdout


def test_existing_database_and_app_are_reused(tmp_path):
    p, calls = _run(tmp_path, "acme-sl", env={"DATABASE_URL": "postgres://u:p@db/x", "EXISTING_APP": "acme-sl"})
    assert p.returncode == 0, p.stderr
    assert not any(c.startswith("apps create") or c.startswith("postgres") for c in calls)
    assert "DATABASE_URL=postgres://u:p@db/x" in next(c for c in calls if c.startswith("secrets set"))


def test_refuses_bad_names_and_missing_key(tmp_path):
    p, _ = _run(tmp_path, "Bad_Name")
    assert p.returncode != 0 and "lowercase" in p.stderr
    p, _ = _run(tmp_path, "ok-name", env={"OPENROUTER_API_KEY": ""})
    assert p.returncode != 0  # no key and no terminal to ask on
