"""Drafting the sandbox config from docker-compose.yml."""
from secondlook import repo_config as rc
from secondlook.cli import main as cli_main
from secondlook.suggest_config import hint_for_review, suggest

COMPOSE = """
services:
  backend:
    build: {context: .}
    environment:
      - DATABASE_URL=postgresql://user:password@db:5432/app
      - REDIS_URL=redis://redis:6379/0
      - DEBUG=1
  db:
    image: postgres:15-alpine
    environment: {POSTGRES_USER: user, POSTGRES_PASSWORD: password, POSTGRES_DB: app}
  redis:
    image: redis:alpine
  search:
    image: example/unknown:1
"""


def _repo(tmp_path, compose=COMPOSE):
    (tmp_path / "docker-compose.yml").write_text(compose)
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "requirements.txt").write_text("fastapi\n")
    return tmp_path


def test_suggest_builds_valid_config(tmp_path):
    res = suggest(str(_repo(tmp_path)))
    cfg = rc.parse(res["yaml"])
    assert not cfg.errors
    by = {s.name: s for s in cfg.sandbox.services}
    assert set(by) == {"db", "redis", "search"}
    assert by["db"].ready == "pg_isready -U user" and by["db"].env["POSTGRES_DB"] == "app"
    assert by["redis"].ready == "redis-cli ping" and by["search"].ready is None
    assert cfg.sandbox.env == {"DATABASE_URL": "postgresql://user:password@db:5432/app",
                               "REDIS_URL": "redis://redis:6379/0"}  # DEBUG doesn't point at a service
    assert "-r backend/requirements.txt" in cfg.sandbox.setup
    assert any("backend" in n for n in res["notes"])


def test_no_compose_and_root_manifest_means_nothing_to_suggest(tmp_path):
    (tmp_path / "requirements.txt").write_text("requests\n")
    assert suggest(str(tmp_path))["yaml"] is None


def test_invalid_compose_is_reported_not_raised(tmp_path):
    (tmp_path / "docker-compose.yml").write_text("services: [unclosed\n")
    res = suggest(str(tmp_path))
    assert res["yaml"] is None and "not valid YAML" in res["notes"][0]


def test_hint_only_when_services_are_not_configured(tmp_path):
    repo = str(_repo(tmp_path))
    hint = hint_for_review(repo, rc.RepoConfig())
    assert hint and "db, redis, search" in hint and "suggest-config" in hint
    configured = rc.parse(suggest(repo)["yaml"])
    assert hint_for_review(repo, configured) is None


def test_cli_write_does_not_overwrite(tmp_path, capsys):
    repo = _repo(tmp_path)
    assert cli_main(["suggest-config", str(repo), "--write"]) == 0
    assert "postgres:15-alpine" in (repo / ".secondlook.yml").read_text()
    assert cli_main(["suggest-config", str(repo), "--write"]) == 1
