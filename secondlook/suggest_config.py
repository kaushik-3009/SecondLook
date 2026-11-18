"""Draft a `.secondlook.yml` sandbox section from the repository's own Docker Compose file.

Tests that need Redis, Postgres or a queue can only prove anything if those
services run next to them. Most projects already describe them in
`docker-compose.yml`, so instead of asking people to write the sandbox config by
hand, read that file: services with an `image:` become sandbox services, and the
app's environment variables that point at them become test environment
variables. Nothing is executed; the compose file is parsed as data.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from .context import safe_read

COMPOSE_FILES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml",
                 "docker-compose.dev.yml", "docker-compose.test.yml")

# Readiness probes for common images, run inside the service container.
_READY = [
    (r"(^|/)(postgres|postgis|timescale)", lambda env: f"pg_isready -U {env.get('POSTGRES_USER', 'postgres')}"),
    (r"(^|/)(mysql|mariadb|percona)", lambda env: "mysqladmin ping -h 127.0.0.1 --silent"),
    (r"(^|/)(redis|valkey|keydb|redis-stack)", lambda env: "redis-cli ping"),
    (r"(^|/)mongo", lambda env: "mongosh --quiet --eval 'db.runCommand({ping:1})'"),
    (r"(^|/)rabbitmq", lambda env: "rabbitmq-diagnostics -q ping"),
    (r"(^|/)(memcached)", lambda env: None),
]


def _env_map(raw) -> dict[str, str]:
    if isinstance(raw, dict):
        return {str(k): "" if v is None else str(v) for k, v in raw.items()}
    out = {}
    for item in raw or []:
        k, _, v = str(item).partition("=")
        out[k.strip()] = v.strip()
    return out


def _ready_for(image: str, env: dict) -> str | None:
    base = image.split("@")[0].split(":")[0].lower()
    for rx, fn in _READY:
        if re.search(rx, base):
            return fn(env)
    return None


def find_compose(repo_dir: str) -> tuple[str, str] | None:
    for name in COMPOSE_FILES:
        text = safe_read(repo_dir, name)
        if text:
            return name, text
    return None


def _python_setup(repo_dir: str) -> str | None:
    """Default setup handles manifests at the root; projects whose Python lives in a
    subfolder (backend/, server/) need their requirements named."""
    root = Path(repo_dir)
    if any((root / m).is_file() for m in ("pyproject.toml", "setup.py", "requirements.txt")):
        return None
    reqs = sorted(str(p.relative_to(root)) for p in root.glob("*/requirements*.txt")
                  if p.is_file() and not p.is_symlink() and ".git" not in p.parts)
    if not reqs:
        return None
    installs = " ".join(f"-r {r}" for r in reqs)
    return ("python -m venv /work/.slvenv && . /work/.slvenv/bin/activate && "
            f"pip install -q -U pip pytest && pip install -q {installs}")


def suggest(repo_dir: str) -> dict:
    """Returns {"yaml": str | None, "compose": str | None, "services": [...], "notes": [...]}."""
    notes: list[str] = []
    found = find_compose(repo_dir)
    services: list[dict] = []
    env: dict[str, str] = {}
    if found:
        name, text = found
        try:
            doc = yaml.safe_load(text) or {}
        except yaml.YAMLError as e:
            return {"yaml": None, "compose": name, "services": [], "notes": [f"{name} is not valid YAML: {e}"]}
        svcs = doc.get("services") or {}
        if not isinstance(svcs, dict):
            svcs = {}
        image_svcs = {k: v for k, v in svcs.items() if isinstance(v, dict) and v.get("image") and not v.get("build")}
        for sname, spec in image_svcs.items():
            s_env = _env_map(spec.get("environment"))
            if any("${" in v for v in s_env.values()):
                notes.append(f"`{sname}` uses ${{...}} variables; fill in literal test values.")
            entry = {"name": sname, "image": str(spec["image"])}
            if s_env:
                entry["env"] = s_env
            ready = _ready_for(entry["image"], s_env)
            if ready:
                entry["ready"] = ready
            services.append(entry)
        # The app's own environment: keep the variables that point at one of those services.
        hosts = set(image_svcs)
        for sname, spec in svcs.items():
            if sname in image_svcs or not isinstance(spec, dict):
                continue
            for k, v in _env_map(spec.get("environment")).items():
                if any(re.search(rf"(^|[/@:]){re.escape(h)}([:/]|$)", v) for h in hosts):
                    env.setdefault(k, v)
        skipped = [k for k, v in svcs.items() if isinstance(v, dict) and v.get("build")]
        if skipped:
            notes.append("Built from source, not added: " + ", ".join(f"`{k}`" for k in skipped)
                         + ". Tests import your code directly instead.")
    setup = _python_setup(repo_dir)
    if not services and not setup:
        return {"yaml": None, "compose": found[0] if found else None, "services": [], "notes": notes}

    sandbox: dict = {}
    if setup:
        sandbox["setup"] = setup
    if env:
        sandbox["env"] = env
    if services:
        sandbox["services"] = services
    body = yaml.safe_dump({"sandbox": sandbox}, sort_keys=False, default_flow_style=False, width=1000)
    header = "# Drafted by Second Look"
    if found:
        header += f" from {found[0]}"
    header += ". Services run next to the tests on a private network with no internet access.\n"
    return {"yaml": header + body, "compose": found[0] if found else None, "services": services, "notes": notes}


def hint_for_review(repo_dir: str, cfg) -> str | None:
    """One line for the review summary when tests likely needed services nobody configured."""
    if getattr(cfg.sandbox, "services", None):
        return None
    found = find_compose(repo_dir)
    if not found:
        return None
    s = suggest(repo_dir)
    if not s["services"]:
        return None
    names = ", ".join(x["name"] for x in s["services"])
    return (f"Tests ran without the services in `{found[0]}` ({names}). Add them to the sandbox so bugs that "
            "need them can be proven: run `secondlook suggest-config` for a ready-made `.secondlook.yml`.")
